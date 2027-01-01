"""SiswaSpecs API — Shape C.

Plan: .hermes/plans/2026-07-29_120430-siswaspec-real-database.md §5.5

Security posture (Q2 = Option 1, public rate-limited writes):
  * POST routes carry NO credential. Defence = CORS + per-IP rate limit +
    validation + honeypot. This is an accepted risk, not a prevented one.
  * CORS is locked to the Netlify origin exactly. Never '*'.
  * All SQL is parameterised. No f-string SQL anywhere in this file.
  * `is_seed` and `status` are never settable from a request body.
  * Reads filter status='approved' from day one, so switching to moderation is a
    default flip rather than a change in the hot path.
  * Errors return a generic message; tracebacks are logged, never serialised.
"""
import asyncio
import hashlib
import logging
import os
import secrets
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

import psycopg
from fastapi import BackgroundTasks, FastAPI, HTTPException, Path, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from psycopg_pool import PoolTimeout
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

import admin
import admin_rakan
import aid_api
import bot_notices
import db
import partner_badge
import photo_image
import photo_store
import photos
import rakan_api
import rakan_applications
import rakan_branches
import rakan_partners
import rakan_rules
import rakan_shop
import shop_taps
from models import (AnswerIn, CourseRequirementOut, QuestionIn, QuestionOut,
                    SubmissionIn, SubmissionOut, TipOut)
from request_ip import client_ip

log = logging.getLogger('siswaspec')
logging.basicConfig(level=logging.INFO)

ALLOWED_ORIGINS = [
    o.strip() for o in os.environ.get(
        'SISWASPEC_ALLOWED_ORIGINS',
        # The primary domain, its www alias, and the old Netlify address,
        # which now redirects to the primary domain.
        'https://siswaspecs.com,https://www.siswaspecs.com,https://siswaspec.netlify.app',
    ).split(',') if o.strip()
]

# client_ip (request_ip.py) trusts Railway's proxy headers so the limiter keys
# on the real client IP. The limiter itself stays here: test_api.py re-imports
# main with new limits, and slowapi adds each import's limits to the same
# Limiter, so a shared one would stack them.
limiter = Limiter(key_func=client_ip, default_limits=[])


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.pool()  # fail fast at boot if the DSN is wrong
    log.info('pool ready; allowed origins=%s', ALLOWED_ORIGINS)
    yield
    if db._pool is not None:
        db._pool.close()


app = FastAPI(title='SiswaSpecs API', version='1.0.0', lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.state.limiter = limiter


def too_many(request: Request, exc: RateLimitExceeded):
    if request.url.path == '/lencana':
        return partner_badge.nothing(429)
    return _rate_limit_exceeded_handler(request, exc)


app.add_exception_handler(RateLimitExceeded, too_many)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=['GET', 'POST', 'OPTIONS'],
    allow_headers=['Content-Type', 'X-Photo-Code'],
    max_age=600,
)
app.include_router(admin.router)
app.include_router(admin_rakan.router)
app.include_router(rakan_api.router)
app.include_router(aid_api.router)


@app.middleware('http')
async def admin_no_store(request, call_next):
    # Every /admin-api and /rakan-api response (errors and 204s included) is
    # private: a CDN or proxy in front must never cache a signed-in answer. Public /api is untouched.
    response = await call_next(request)
    if request.url.path.startswith(('/admin-api', '/rakan-api', '/bot-api')):
        response.headers['Cache-Control'] = 'no-store'
    return response

WRITE_LIMIT = os.environ.get('SISWASPEC_WRITE_LIMIT', '5/minute')
VOTE_LIMIT = os.environ.get('SISWASPEC_VOTE_LIMIT', '30/minute')
# Reads are per visitor only (site audit, 2026-12-08): enough that one client
# can't keep the small DB pool busy for everyone. A page load makes two reads,
# so 120 a minute leaves room for a campus of students behind one IP. There is
# deliberately no global read cap: one client could use it up and block reads
# for every visitor.
READ_LIMIT = os.environ.get('SISWASPEC_READ_LIMIT', '120/minute')

# Coarse ceiling across ALL clients combined, independent of per-IP limits.
#
# WHY THIS EXISTS: client_ip() trusts the leftmost X-Forwarded-For entry.
# Proxies APPEND, so a client-supplied XFF should land leftmost and win --
# meaning a rotating fake IP ought to reset the per-IP bucket every request.
# A live probe showed it does NOT work today: rotating 203.0.113.x produced
# [201 x5, 429, 429, 429], identical to the no-XFF control. Railway's edge is
# evidently overwriting the header.
#
# But that is PLATFORM behaviour this code does not own and cannot enforce. If
# Railway changes it, or this service moves behind a different proxy, the per-IP
# limit silently becomes useless and public writes have no defence left. This
# global cap is the floor that survives that change: it cannot be bypassed by
# forging any header, because it does not read one.
#
# Sized to be invisible to real traffic (a community site of this size will not
# see 60 writes a minute across all visitors) while capping a determined
# spammer's throughput even in the worst case.
# Order matters: slowapi checks the decorator nearest the function first and
# stops at a refusal. Keep the per-visitor limit nearest, or one visitor's
# refused requests use up everyone's allowance.
#
# Use shared_limit with a scope on any route with an id in its path, and for any
# cap several routes share. Plain limit() counts each URL apart, so every post
# would get an allowance of its own.
GLOBAL_WRITE_LIMIT = os.environ.get('SISWASPEC_GLOBAL_WRITE_LIMIT', '60/minute')

# Implemented as a second decorator on the SAME limiter with a constant key,
# rather than a second Limiter instance. Two instances would each want their own
# app.state registration and only one RateLimitExceeded handler would be active,
# so the other's 429 would surface as an unhandled 500.
GLOBAL_KEY = lambda request: 'global'  # noqa: E731 - intentional constant key

# Photo uploads. Students on one campus can share a connection, so 20 a day is
# as low as this should go. Views get their own generous limit: one page shows
# many photos, and they must not use up READ_LIMIT.
PHOTO_LIMIT = os.environ.get('SISWASPEC_PHOTO_LIMIT', '3/minute;20/day')
GLOBAL_PHOTO_LIMIT = os.environ.get('SISWASPEC_GLOBAL_PHOTO_LIMIT', '30/minute')
GLOBAL_PHOTO_KEY = lambda request: 'global-photo'  # noqa: E731 - intentional constant key
PHOTO_READ_LIMIT = os.environ.get('SISWASPEC_PHOTO_READ_LIMIT', '600/minute')

# Photos are cleaned and stored on their own two threads. The shared threads
# answer every other route, so stuck uploads must never hold those.
PHOTO_BODY_SECONDS = 60
PHOTO_QUEUE_MAX = 8  # being handled or waiting for a thread; the rest get 503
photo_threads = ThreadPoolExecutor(max_workers=2, thread_name_prefix='photo')
photos_in_hand = 0  # only touched on the event loop

# Helpful votes get the same kind of floor: a global cap no forged header can
# reset (site audit, 2026-12-08). Sized well above real traffic.
GLOBAL_VOTE_LIMIT = os.environ.get('SISWASPEC_GLOBAL_VOTE_LIMIT', '120/minute')
GLOBAL_VOTE_KEY = lambda request: 'global-vote'  # noqa: E731 - intentional constant key

# One counted vote per visitor per review per Malaysian day. A repeat is not an
# error: the site un-votes locally (there is no un-vote endpoint) and may send
# the vote again, and it rolls back and shows a toast on any non-2xx. So a
# repeat gets 200 with the unchanged count.
#
# Held in memory, keyed by a hash of IP + review id, never the IP itself; it
# resets on restart and is cleared if it grows past VOTE_SEEN_MAX, so the worst
# case is an occasional extra vote. Fine for one instance; several instances
# would each keep their own set.
# "Laporkan" (site audit, 2026-12-12). One report per visitor per post; the
# REPORT_HIDE_AT-th different visitor hides the post (status pending) until the
# owner restores it. Visitors are stored as a salted hash of the IP, never the
# IP. Set SISWASPEC_IP_SALT on Railway so the hash survives restarts; without
# it a random salt is used and a restart lets a visitor report again.
REPORT_LIMIT = os.environ.get('SISWASPEC_REPORT_LIMIT', '10/minute')
GLOBAL_REPORT_LIMIT = os.environ.get('SISWASPEC_GLOBAL_REPORT_LIMIT', '60/minute')
GLOBAL_REPORT_KEY = lambda request: 'global-report'  # noqa: E731 - intentional constant key
REPORT_HIDE_AT = 3

# Taps on the nearby shops' buttons (shop_taps.py). Their own allowance, so a
# flood of taps can never stop a review from being posted.
TAP_LIMIT = os.environ.get('SISWASPEC_TAP_LIMIT', '30/minute')
GLOBAL_TAP_LIMIT = os.environ.get('SISWASPEC_GLOBAL_TAP_LIMIT', '300/minute')
GLOBAL_TAP_KEY = lambda request: 'global-tap'  # noqa: E731 - intentional constant key

# Applications to become a partner shop (rakan_applications.py). A shop sends
# one; a few more leaves room for a mistake.
APPLY_LIMIT = os.environ.get('SISWASPEC_APPLY_LIMIT', '3/minute;10/day')
GLOBAL_APPLY_LIMIT = os.environ.get('SISWASPEC_GLOBAL_APPLY_LIMIT', '20/minute')
GLOBAL_APPLY_KEY = lambda request: 'global-apply'  # noqa: E731 - intentional constant key
# The owner's assistant asks every 15 minutes (bot_notices.py).
BOT_LIMIT = os.environ.get('SISWASPEC_BOT_LIMIT', '20/minute')
IP_SALT = os.environ.get('SISWASPEC_IP_SALT') or secrets.token_hex(16)
if not os.environ.get('SISWASPEC_IP_SALT'):
    log.warning('SISWASPEC_IP_SALT not set: report hashes use a random salt until restart')
REPORT_TABLES = {'submission': 'laptop_submissions', 'question': 'qa_questions', 'answer': 'qa_answers'}


def reporter_hash(ip: str) -> str:
    return hashlib.sha256(f'{IP_SALT}:{ip}'.encode()).hexdigest()[:32]


MYT = timezone(timedelta(hours=8))
VOTE_SEEN_MAX = 50_000
_votes_seen: dict[str, str] = {}
_votes_lock = threading.Lock()


def _vote_key(ip: str, submission_id: str) -> str:
    return hashlib.sha256(f'{ip}|{submission_id}'.encode()).hexdigest()[:24]


def already_voted_today(ip: str, submission_id: str) -> bool:
    with _votes_lock:
        return _votes_seen.get(_vote_key(ip, submission_id)) == datetime.now(MYT).date().isoformat()


def remember_vote(ip: str, submission_id: str) -> None:
    with _votes_lock:
        if len(_votes_seen) >= VOTE_SEEN_MAX:
            _votes_seen.clear()
        _votes_seen[_vote_key(ip, submission_id)] = datetime.now(MYT).date().isoformat()


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    # Log the real error; return nothing useful to a prober.
    log.exception('unhandled error on %s %s', request.method, request.url.path)
    return JSONResponse(status_code=500, content={'error': 'internal error'})


def new_id(prefix: str) -> str:
    return f'{prefix}{uuid.uuid4().hex[:12]}'


def honeypot_tripped(payload) -> bool:
    """A filled honeypot means a bot. Return 201-looking success and drop it.

    Responding with an error teaches the bot to retry without the field.
    """
    return bool(getattr(payload, 'website', '').strip())


# ----------------------------------------------------------------- health -----
@app.get('/health')
def health():
    try:
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute('select 1 as ok')
                cur.fetchone()
        return {'ok': True}
    except Exception:
        log.exception('health check failed')
        raise HTTPException(status_code=503, detail='database unavailable')


# ------------------------------------------------------------------ reads -----
# Sample rows (is_seed) stay in the database but are never served: the site
# shows only what real people sent (site repo, docs/specs/real-data-only.md).
@app.get('/api/submissions', response_model=list[SubmissionOut])
@limiter.limit(READ_LIMIT)
def get_submissions(request: Request):
    if photo_store.enabled():
        try:
            with db.pool().connection() as conn:
                rows = conn.execute("""
                    select s.*, (p.submission_id is not null) as has_photo
                    from laptop_submissions s
                    left join submission_photos p
                        on p.submission_id = s.id and p.status = 'approved'
                    where s.status = 'approved' and not s.is_seed
                    order by s.created_at desc
                """).fetchall()
            return [db.submission_out(r) for r in rows]
        except psycopg.errors.UndefinedTable:
            log.error('photos: tables missing; run migrations/2026-12-24_review_photos.sql')
    with db.pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                select * from laptop_submissions
                where status = 'approved' and not is_seed
                order by created_at desc
            """)
            return [db.submission_out(r) for r in cur.fetchall()]


@app.get('/api/qa', response_model=list[QuestionOut])
@limiter.limit(READ_LIMIT)
def get_qa(request: Request):
    with db.pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                select * from qa_questions
                where status = 'approved' and not is_seed
                order by created_at desc
            """)
            questions = cur.fetchall()
            cur.execute("""
                select * from qa_answers
                where status = 'approved' and not is_seed
                order by created_at asc
            """)
            grouped: dict[str, list] = {}
            for row in cur.fetchall():
                grouped.setdefault(row['question_id'], []).append(db.answer_out(row))
    return [db.question_out(q, grouped.get(q['id'], [])) for q in questions]


@app.get('/api/tips', response_model=list[TipOut])
@limiter.limit(READ_LIMIT)
def get_tips(request: Request):
    with db.pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute('select * from survival_tips order by id')
            return [db.tip_out(r) for r in cur.fetchall()]


@app.get('/api/course-requirements', response_model=list[CourseRequirementOut])
@limiter.limit(READ_LIMIT)
def get_course_requirements(request: Request):
    with db.pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute('select * from course_requirements order by category')
            return [db.requirement_out(r) for r in cur.fetchall()]


# ----------------------------------------------------------------- writes -----
@app.post('/api/submissions', status_code=201)
@limiter.shared_limit(GLOBAL_WRITE_LIMIT, scope='write', key_func=GLOBAL_KEY)
@limiter.limit(WRITE_LIMIT)
def create_submission(request: Request, payload: SubmissionIn):
    if honeypot_tripped(payload):
        log.info('honeypot tripped on /api/submissions')
        return {'id': new_id('s'), 'accepted': True}

    sid = new_id('s')
    try:
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    insert into laptop_submissions
                      (id, name, university, course, course_category, laptop_brand,
                       laptop_model, cpu, gpu, ram_gb, storage_gb, price_rm,
                       rating, review_text, helpful_count, is_seed)
                    values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,false)
                """, (sid, payload.name, payload.university, payload.course,
                      payload.courseCategory, payload.laptopBrand,
                      payload.laptopModel, payload.cpu, payload.gpu,
                      payload.ramGb, payload.storageGb, payload.priceRm,
                      payload.rating, payload.reviewText))
    except psycopg.errors.CheckViolation:
        raise HTTPException(status_code=400, detail='a field failed validation')
    # After the review is committed: a photo problem can never lose a review.
    code = photos.issue_code(sid)
    return {'id': sid, 'accepted': True, **({'photoCode': code} if code else {})}


async def read_capped(request: Request, limit: int) -> bytes:
    """The raw body, or 413 as soon as it passes the limit, 408 if it stalls."""
    body = bytearray()
    try:
        async with asyncio.timeout(PHOTO_BODY_SECONDS):
            async for chunk in request.stream():
                body += chunk
                if len(body) > limit:
                    raise HTTPException(status_code=413, detail='photo too large')
    except TimeoutError:
        raise HTTPException(status_code=408, detail='upload too slow')
    except ClientDisconnect:  # a phone lost its signal: nobody to answer
        raise HTTPException(status_code=400, detail='upload stopped')
    return bytes(body)


async def on_photo_thread(work, *args):
    global photos_in_hand
    if photos_in_hand >= PHOTO_QUEUE_MAX:
        raise HTTPException(status_code=503, detail='photos are busy')
    photos_in_hand += 1
    try:
        return await asyncio.get_running_loop().run_in_executor(photo_threads, work, *args)
    finally:
        photos_in_hand -= 1


@app.post('/api/submissions/{submission_id}/photo', status_code=201)
@limiter.shared_limit(GLOBAL_PHOTO_LIMIT, scope='photo', key_func=GLOBAL_PHOTO_KEY)
@limiter.shared_limit(PHOTO_LIMIT, scope='photo')  # nearest the function = checked first, so refusals cost others nothing
async def upload_photo(request: Request, submission_id: str):
    if not photo_store.enabled():
        raise HTTPException(status_code=503, detail='photos not available')
    code = request.headers.get('x-photo-code', '')
    try:
        await run_in_threadpool(photos.check, submission_id, code)
        await on_photo_thread(photos.save, submission_id, code,
                              await read_capped(request, photo_image.MAX_BYTES))
    except photos.BadCode:
        raise HTTPException(status_code=403, detail='upload code not valid')
    except photos.Paused:
        raise HTTPException(status_code=503, detail='photos are paused')
    except photo_image.BadPhoto:
        raise HTTPException(status_code=422, detail='not a readable photo')
    except photo_store.StoreDown:
        log.exception('photos: bucket not reachable')
        raise HTTPException(status_code=503, detail='photos not available')
    except psycopg.errors.UndefinedTable:
        log.error('photos: tables missing; run migrations/2026-12-24_review_photos.sql')
        raise HTTPException(status_code=503, detail='photos not available')
    return {'accepted': True}


@app.get('/api/submissions/{submission_id}/photo')
@limiter.shared_limit(PHOTO_READ_LIMIT, scope='photo-view')
def get_photo(request: Request, submission_id: str, size: Literal['card', 'full'] = 'card'):
    url = photos.public_url(submission_id, size)
    if url is None:
        raise HTTPException(status_code=404, detail='photo not found')
    # Remembered for 5 minutes, less than the link's 10.
    return RedirectResponse(url, status_code=302,
                            headers={'Cache-Control': 'private, max-age=300'})


@app.post('/api/qa/questions', status_code=201)
@limiter.shared_limit(GLOBAL_WRITE_LIMIT, scope='write', key_func=GLOBAL_KEY)
@limiter.limit(WRITE_LIMIT)
def create_question(request: Request, payload: QuestionIn):
    if honeypot_tripped(payload):
        log.info('honeypot tripped on /api/qa/questions')
        return {'id': new_id('q'), 'accepted': True}

    qid = new_id('q')
    try:
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    insert into qa_questions
                      (id, question_title, question_body, asked_by, course_tag, is_seed)
                    values (%s,%s,%s,%s,%s,false)
                """, (qid, payload.questionTitle, payload.questionBody,
                      payload.askedBy, payload.courseTag))
    except psycopg.errors.CheckViolation:
        raise HTTPException(status_code=400, detail='a field failed validation')
    return {'id': qid, 'accepted': True}


@app.post('/api/qa/{question_id}/answers', status_code=201)
@limiter.shared_limit(GLOBAL_WRITE_LIMIT, scope='write', key_func=GLOBAL_KEY)
@limiter.shared_limit(WRITE_LIMIT, scope='answer')
def create_answer(request: Request, question_id: str, payload: AnswerIn):
    if honeypot_tripped(payload):
        log.info('honeypot tripped on /api/qa/answers')
        return {'id': new_id('a'), 'accepted': True}

    aid = new_id('a')
    try:
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    insert into qa_answers
                      (id, question_id, body, answered_by, is_seed)
                    select %s, %s, %s, %s, false
                    where exists (
                        select 1 from qa_questions
                        where id = %s and status = 'approved' and not is_seed
                    )
                """, (aid, question_id, payload.answerBody,
                      payload.answeredBy, question_id))
                if cur.rowcount == 0:
                    raise HTTPException(status_code=404, detail='question not found')
    except psycopg.errors.CheckViolation:
        raise HTTPException(status_code=400, detail='a field failed validation')
    return {'id': aid, 'accepted': True}


@app.post('/api/submissions/{submission_id}/helpful')
@limiter.shared_limit(GLOBAL_VOTE_LIMIT, scope='vote', key_func=GLOBAL_VOTE_KEY)
@limiter.shared_limit(VOTE_LIMIT, scope='vote')
def mark_helpful(request: Request, submission_id: str):
    ip = client_ip(request)
    repeat = already_voted_today(ip, submission_id)
    with db.pool().connection() as conn:
        with conn.cursor() as cur:
            if repeat:
                cur.execute("""
                    select helpful_count from laptop_submissions
                    where id = %s and status = 'approved' and not is_seed
                """, (submission_id,))
            else:
                cur.execute("""
                    update laptop_submissions
                    set helpful_count = helpful_count + 1
                    where id = %s and status = 'approved' and not is_seed
                    returning helpful_count
                """, (submission_id,))
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail='submission not found')
    if not repeat:
        remember_vote(ip, submission_id)
    return {'helpfulCount': row['helpful_count']}


def report_post(request: Request, kind: str, post_id: str) -> dict:
    """Record one visitor's report; hide the post at REPORT_HIDE_AT visitors."""
    table = REPORT_TABLES[kind]  # fixed names from the dict above, never from the request
    try:
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute(f"""
                    select 1 from {table}
                    where id = %s and status = 'approved' and not is_seed
                """, (post_id,))
                if cur.fetchone() is None:
                    raise HTTPException(status_code=404, detail='post not found')
                cur.execute("""
                    insert into post_reports (kind, post_id, reporter) values (%s, %s, %s)
                    on conflict do nothing
                """, (kind, post_id, reporter_hash(client_ip(request))))
                cur.execute('select count(*) as n from post_reports where kind = %s and post_id = %s',
                            (kind, post_id))
                hidden = cur.fetchone()['n'] >= REPORT_HIDE_AT
                if hidden:
                    cur.execute(f"""
                        update {table} set status = 'pending'
                        where id = %s and status = 'approved'
                    """, (post_id,))
                    log.info('report: %s %s hidden after %s reports', kind, post_id, REPORT_HIDE_AT)
    except psycopg.errors.UndefinedTable:
        log.error('report: post_reports table missing; run migrations/2026-12-12_post_reports.sql')
        raise HTTPException(status_code=503, detail='reports not available yet')
    return {'reported': True, 'hidden': hidden}


@app.post('/api/submissions/{submission_id}/report')
@limiter.shared_limit(GLOBAL_REPORT_LIMIT, scope='report', key_func=GLOBAL_REPORT_KEY)
@limiter.shared_limit(REPORT_LIMIT, scope='report')
def report_submission(request: Request, submission_id: str):
    return report_post(request, 'submission', submission_id)


@app.post('/api/qa/answers/{answer_id}/report')
@limiter.shared_limit(GLOBAL_REPORT_LIMIT, scope='report', key_func=GLOBAL_REPORT_KEY)
@limiter.shared_limit(REPORT_LIMIT, scope='report')
def report_answer(request: Request, answer_id: str):
    return report_post(request, 'answer', answer_id)


@app.post('/api/qa/{question_id}/report')
@limiter.shared_limit(GLOBAL_REPORT_LIMIT, scope='report', key_func=GLOBAL_REPORT_KEY)
@limiter.shared_limit(REPORT_LIMIT, scope='report')
def report_question(request: Request, question_id: str):
    return report_post(request, 'question', question_id)


@app.post('/api/shops/{shop_id}/tap/{kind}', status_code=204)
# shared_limit: plain limit() counts each URL apart, so every shop would get its
# own allowance.
@limiter.shared_limit(GLOBAL_TAP_LIMIT, scope='tap', key_func=GLOBAL_TAP_KEY)
@limiter.shared_limit(TAP_LIMIT, scope='tap')
def tap_shop(request: Request,
             shop_id: Annotated[str, Path(pattern=r'^[a-z0-9][a-z0-9-]{1,59}$')],
             kind: Literal['directions', 'phone', 'whatsapp', 'open', 'code', 'website', 'social']):
    # Always 204, also when a cap left the tap out: the page ignores the reply.
    if kind not in ('directions', 'phone'):  # only a partner's card has these
        try:
            if not rakan_partners.is_live_tap_id(shop_id):
                return
        except psycopg.errors.UndefinedTable:
            return
    try:
        shop_taps.record(shop_id, kind, client_ip(request))
    except (psycopg.errors.UndefinedTable, psycopg.errors.CheckViolation):
        log.error('shop taps: run migrations/2026-12-24_shop_taps.sql and 2026-12-30_shop_links.sql')
        raise HTTPException(status_code=503, detail='shop taps not available yet')


# --------------------------------------------------- the owner's assistant ---
@app.get('/bot-api/notices')
@limiter.limit(BOT_LIMIT)
def get_bot_notices(request: Request):
    try:
        if not bot_notices.use_key(request.headers.get('authorization')):
            raise HTTPException(status_code=401, detail='wrong key')
        return bot_notices.current()
    except psycopg.errors.UndefinedTable:
        log.error('bot: table missing; run migrations/2026-12-28_bot_key.sql')
        raise HTTPException(status_code=503, detail='notices not available yet')
    except (PoolTimeout, psycopg.OperationalError):
        log.exception('bot notices: database unavailable')
        raise HTTPException(status_code=503, detail='database unavailable')


# ---------------------------------------------------- partner shops (Rakan) ---
def rakan_off() -> HTTPException:
    log.error('rakan: tables or columns missing; run migrations/*_rakan_*.sql and *_shop_pin.sql')
    return HTTPException(status_code=503, detail='partners not available yet')


@app.post('/api/partner-applications', status_code=201)
@limiter.shared_limit(GLOBAL_APPLY_LIMIT, scope='apply', key_func=GLOBAL_APPLY_KEY)
@limiter.limit(APPLY_LIMIT)
def apply_as_partner(request: Request, payload: rakan_rules.ApplicationIn):
    if not honeypot_tripped(payload):
        try:
            rakan_applications.add(payload)
        except rakan_applications.Paused:
            raise HTTPException(status_code=503, detail='applications are paused')
        except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn):
            raise rakan_off()
    return {'accepted': True}


@app.get('/api/partners')
@limiter.limit(READ_LIMIT)
def get_partners(request: Request, background: BackgroundTasks):
    try:
        out = rakan_partners.cards()
    except psycopg.errors.UndefinedTable:
        raise rakan_off()
    if rakan_partners.housekeeping_due():
        background.add_task(rakan_partners.housekeeping)
    return out


@app.get('/api/partners/{partner_id}/photo/{photo_id}')
@limiter.shared_limit(PHOTO_READ_LIMIT, scope='photo-view')
def get_partner_photo(request: Request, partner_id: str, photo_id: str,
                      size: Literal['card', 'full'] = 'card'):
    try:
        url = rakan_partners.photo_url(partner_id, photo_id, size)
    except psycopg.errors.UndefinedTable:
        raise rakan_off()
    if url is None:
        raise HTTPException(status_code=404, detail='photo not found')
    return RedirectResponse(url, status_code=302,
                            headers={'Cache-Control': 'private, max-age=300'})


# Visitors of shops' websites reach this through the site's forward, so many can
# look like one address: the roomy limit of the photos, in a count of its own.
@app.get('/lencana')
@limiter.shared_limit(PHOTO_READ_LIMIT, scope='badge')
def get_partner_badge(request: Request, kedai: str = '', saiz: str = '', bahasa: str = '',
                      warna: str = ''):
    try:
        return partner_badge.show(kedai, saiz, bahasa, warna)
    except (psycopg.Error, PoolTimeout):
        log.exception('rakan: the badge could not be read')
        return partner_badge.nothing(503)


async def clean_upload(request: Request, add, *args):
    """Read the picture in the body and give it to add, on a photo thread."""
    if not photo_store.enabled():
        raise HTTPException(status_code=503, detail='photos not available')
    data = await read_capped(request, photo_image.MAX_BYTES)
    try:
        return await on_photo_thread(add, *args, data)
    except photo_image.BadPhoto:
        raise HTTPException(status_code=422, detail='not a readable photo')


async def keep_card_photo(request: Request, add, partner_id: str, label: str) -> dict:
    photo_id, rev = await clean_upload(request, add, partner_id, label)
    return {'id': photo_id, 'rev': rev}


@app.post('/admin-api/partners/{partner_id}/photos', status_code=201,
          dependencies=admin_rakan.WRITE)
async def upload_partner_photo(request: Request, partner_id: str, label: rakan_rules.PhotoLabel):
    out = await keep_card_photo(request, rakan_partners.add_photo, partner_id, label)
    await run_in_threadpool(admin_rakan.note, request, 'partner-photo', 'partner', partner_id)
    return out


@app.post('/rakan-api/photos', status_code=201, dependencies=rakan_api.PHOTO)
async def upload_own_photo(request: Request, row: rakan_api.Shop, label: rakan_rules.PhotoLabel):
    rakan_shop.check_open(row)  # before the photo is read
    return await keep_card_photo(request, rakan_shop.add_photo, row['id'], label)


@app.post('/rakan-api/branch-photos', status_code=201, dependencies=rakan_api.PHOTO)
async def upload_branch_photo(request: Request, row: rakan_api.Shop):
    rakan_shop.check_open(row)  # before the photo is read
    return {'id': await clean_upload(request, rakan_branches.add_photo, row['id'])}


@app.post('/rakan-api/certificate', status_code=201, dependencies=rakan_api.CERTIFICATE)
async def upload_certificate(request: Request, row: rakan_api.Shop):
    rakan_shop.check_open(row)  # before the picture is read
    await clean_upload(request, rakan_shop.add_certificate, row['id'])
    return {'status': 'waiting'}
