"""Admin routes under /admin-api: login, logout, session, moderation, log.

Security posture:
  * Every route answers 503 until all four ADMIN_* variables are set. The env
    is read on each request, so rotating ADMIN_SESSION_KEY signs everyone out
    without a restart.
  * Login checks the password AND the code before deciding, and claims a TOTP
    step or recovery code only when the password is right, so a wrong-password
    attempt cannot burn the owner's valid code. Every failure gets the same
    401 body; 5 failures lock login for everyone for 15 minutes.
  * The session is an HMAC-signed expiry in a __Host- cookie (HttpOnly, Secure,
    SameSite=Strict). Writes also need `X-Admin: 1` and an allowed Origin.
  * Moderation SQL is parameterised; table names come only from TABLES.
    Seed rows are never listed or changed.
"""
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from limits import parse as parse_limit
from psycopg.errors import UndefinedTable
from pydantic import BaseModel, Field

import admin_overview
import admin_store
import bot_notices
import db
import photo_store
import photos
from admin_auth import make_session, matching_step, recovery_hash, session_expiry, verify_password
from request_ip import client_ip

now: Callable[[], float] = time.time  # tests monkeypatch this

# Serialises check-lock -> verify -> record in login, so parallel attempts
# cannot all pass the lock check before any failure is counted (5 is exact).
# Assumes ONE process: the Procfile runs a single uvicorn worker. With several
# workers each would have its own lock and this guarantee would not hold.
_login_lock = threading.Lock()

ENV_NAMES = ('ADMIN_PASSWORD_HASH', 'ADMIN_TOTP_SECRET', 'ADMIN_RECOVERY_HASHES',
             'ADMIN_SESSION_KEY')
COOKIE = '__Host-ss_admin'
SESSION_TTL = 8 * 3600
WRONG = 'Wrong password or code'
RECOVERY_FORMAT = re.compile(r'[A-Za-z0-9]{4}-[A-Za-z0-9]{4}')

# Copy of main.REPORT_TABLES (admin.py cannot import main). The only source of
# table names in this module's SQL.
TABLES = {'submission': 'laptop_submissions', 'question': 'qa_questions', 'answer': 'qa_answers'}
POST_ID_MAX = 64  # post_reports.post_id limit

# Same salt rule as main.reporter_hash; without SISWASPEC_IP_SALT the log's
# ip_hash only matches within one process.
IP_SALT = os.environ.get('SISWASPEC_IP_SALT') or secrets.token_hex(16)


def configured() -> bool:
    return all(os.environ.get(name) for name in ENV_NAMES)


def require_configured() -> None:
    if not configured():
        raise HTTPException(status_code=503, detail='Admin not configured')


router = APIRouter(prefix='/admin-api', dependencies=[Depends(require_configured)])


def allowed_origins() -> list[str]:
    # Parsed exactly as main.ALLOWED_ORIGINS is.
    return [
        o.strip() for o in os.environ.get(
            'SISWASPEC_ALLOWED_ORIGINS',
            'https://siswaspecs.com,https://www.siswaspecs.com,https://siswaspec.netlify.app',
        ).split(',') if o.strip()
    ]


def ip_hash(request: Request) -> str:
    return hashlib.sha256(f'{IP_SALT}:{client_ip(request)}'.encode()).hexdigest()[:32]


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def require_admin(request: Request) -> int:
    """The session's expiry (unix seconds), or 401."""
    value = request.cookies.get(COOKIE)
    expiry = session_expiry(os.environ['ADMIN_SESSION_KEY'], value, now()) if value else None
    if expiry is None:
        raise HTTPException(status_code=401, detail='Not signed in')
    return expiry


def require_write(request: Request) -> None:
    if (request.headers.get('x-admin') != '1'
            or request.headers.get('origin') not in allowed_origins()):
        raise HTTPException(status_code=403, detail='Forbidden')


def login_rate_limit(request: Request) -> None:
    # Uses the app's own slowapi Limiter storage. Not the decorator: that would
    # need main's Limiter object here, and admin.py cannot import main.
    limit = parse_limit(os.environ.get('SISWASPEC_ADMIN_LOGIN_LIMIT', '10/minute'))
    if not request.app.state.limiter.limiter.hit(limit, 'admin-login', client_ip(request)):
        raise HTTPException(status_code=429, detail='Too many requests')


def set_session_cookie(response: Response, value: str, max_age: int) -> None:
    response.set_cookie(COOKIE, value, max_age=max_age, path='/', secure=True,
                        httponly=True, samesite='strict')


def _code_matches(code: str, t: float) -> tuple[str, object] | None:
    """('step', n) or ('recovery', hash) when the code is valid; nothing is claimed."""
    step = matching_step(os.environ['ADMIN_TOTP_SECRET'], code, t)
    if step is not None:
        return ('step', step)
    # Codes are lowercase by construction; phone keyboards may capitalise them.
    recovery = code.strip().lower()
    if RECOVERY_FORMAT.fullmatch(recovery):
        h = recovery_hash(recovery)
        known = [x.strip().lower() for x in os.environ['ADMIN_RECOVERY_HASHES'].split(',')]
        if any(hmac.compare_digest(h, k) for k in known if k):
            return ('recovery', h)
    return None


class LoginIn(BaseModel):
    password: str = Field(max_length=200)
    code: str = Field(max_length=20)


@router.post('/login', status_code=204,
             dependencies=[Depends(require_write), Depends(login_rate_limit)])
def login(request: Request, payload: LoginIn):
    # Sync route (runs in the threadpool), so a blocking lock is fine here.
    with _login_lock:
        t = now()
        until = admin_store.locked_until(t)
        if until is not None:
            return JSONResponse(status_code=429,
                                content={'detail': 'Locked', 'until': iso(until)})

        password_ok = verify_password(payload.password, os.environ['ADMIN_PASSWORD_HASH'])
        match = _code_matches(payload.code.strip(), t)
        if not password_ok:
            detail = 'wrong password'
        elif match is None:
            detail = 'wrong code'
        elif match[0] == 'step' and not admin_store.claim_step(match[1]):
            detail = 'code already used'
        elif match[0] == 'recovery' and not admin_store.claim_recovery(match[1]):
            detail = 'recovery code already used'
        else:
            detail = ''

        if detail:
            admin_store.record_failure(t)
            admin_store.log('login', False, detail=detail, ip_hash=ip_hash(request))
            raise HTTPException(status_code=401, detail=WRONG)

        admin_store.record_success()
        admin_store.log('login', True, detail=match[0], ip_hash=ip_hash(request))
        response = Response(status_code=204)
        value = make_session(os.environ['ADMIN_SESSION_KEY'], t, SESSION_TTL)
        set_session_cookie(response, value, SESSION_TTL)
        return response


@router.post('/logout', status_code=204, dependencies=[Depends(require_write)])
def logout(request: Request):
    # Clearing the cookie needs no session; only a real sign-out is logged.
    try:
        require_admin(request)
        admin_store.log('logout', True, ip_hash=ip_hash(request))
    except HTTPException:
        pass
    response = Response(status_code=204)
    set_session_cookie(response, '', 0)
    return response


@router.get('/session')
def session(expiry: int = Depends(require_admin)):
    return {'expiresAt': iso(expiry)}


# ------------------------------------------------------------- moderation -----
# Every post of the three kinds, one row shape. Only fixed SQL; no input.
_POSTS = """
    select 'submission' as kind, s.id, s.name as author,
           s.laptop_brand || ' ' || s.laptop_model as title, s.review_text as text,
           null::text as question_title, s.status, s.created_at,
           (select count(*) from post_reports r
            where r.kind = 'submission' and r.post_id = s.id)::int as reports,
           0 as answers
    from laptop_submissions s where not s.is_seed
    union all
    select 'question', q.id, q.asked_by, q.question_title, q.question_body,
           null::text, q.status, q.created_at,
           (select count(*) from post_reports r
            where r.kind = 'question' and r.post_id = q.id)::int,
           (select count(*) from qa_answers x where x.question_id = q.id)::int
    from qa_questions q where not q.is_seed
    union all
    select 'answer', a.id, a.answered_by, null::text, a.body,
           q.question_title, a.status, a.created_at,
           (select count(*) from post_reports r
            where r.kind = 'answer' and r.post_id = a.id)::int,
           0
    from qa_answers a join qa_questions q on q.id = a.question_id
    where not a.is_seed
"""

# Filter, order and limit per list; keys are the only accepted ?list= values.
_LISTS = {
    'reported': "where status = 'approved' and reports >= 1 "
                'order by reports desc, created_at desc, id',
    'hidden': "where status in ('pending', 'rejected') order by created_at desc, id limit 200",
    'latest': 'order by created_at desc, id limit 50',
}


def iso_dt(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def post_out(r: dict, with_photo: set[str]) -> dict:
    return {'kind': r['kind'], 'id': r['id'], 'author': r['author'], 'title': r['title'],
            'text': r['text'], 'questionTitle': r['question_title'], 'status': r['status'],
            'reports': r['reports'], 'createdAt': iso_dt(r['created_at']),
            'answers': r['answers'],
            'hasPhoto': r['kind'] == 'submission' and r['id'] in with_photo}


@router.get('/posts', dependencies=[Depends(require_admin)])
def posts(list_name: Literal['reported', 'hidden', 'latest'] = Query(alias='list')):
    with db.pool().connection() as conn:
        rows = conn.execute(f'select * from ({_POSTS}) p {_LISTS[list_name]}').fetchall()
        with_photo = photos.having(conn, [r['id'] for r in rows if r['kind'] == 'submission'])
    return [post_out(r, with_photo) for r in rows]


def set_status(request: Request, action: str, kind: str, post_id: str) -> dict:
    """Hide (rejected) or unhide (approved, reports cleared) one non-seed post, or 404."""
    status = 'rejected' if action == 'hide' else 'approved'
    table = TABLES.get(kind)
    found = False
    if table is not None and 1 <= len(post_id) <= POST_ID_MAX:
        with db.pool().connection() as conn:  # one transaction, committed on exit
            found = conn.execute(
                f'update {table} set status = %s where id = %s and not is_seed returning id',
                (status, post_id),
            ).fetchone() is not None
            if found and action == 'unhide':
                conn.execute('delete from post_reports where kind = %s and post_id = %s',
                             (kind, post_id))
    admin_store.log(action, found, kind if table else None, post_id[:POST_ID_MAX],
                    detail='' if found else ('not found' if table else 'unknown kind'),
                    ip_hash=ip_hash(request))
    if not found:
        raise HTTPException(status_code=404, detail='Post not found')
    return {'status': status}


@router.post('/posts/{kind}/{post_id}/hide',
             dependencies=[Depends(require_admin), Depends(require_write)])
def hide(request: Request, kind: str, post_id: str):
    return set_status(request, 'hide', kind, post_id)


@router.post('/posts/{kind}/{post_id}/unhide',
             dependencies=[Depends(require_admin), Depends(require_write)])
def unhide(request: Request, kind: str, post_id: str):
    return set_status(request, 'unhide', kind, post_id)


class Refused(Exception):
    """A post that cannot be deleted: (HTTP status, detail)."""


def delete_rows(kind: str, post_id: str) -> int | None:
    """Delete one hidden post with its reports, and a question's answers with
    theirs. The number of answers, or None when a review's photo must go first."""
    table = TABLES[kind]
    with db.pool().connection() as conn:  # one transaction, committed on exit
        # The lock also keeps out a new answer or photo until this is done.
        row = conn.execute(f'select status from {table} where id = %s and not is_seed '
                           'for update', (post_id,)).fetchone()
        if row is None:
            raise Refused(404, 'not found')
        if row['status'] == 'approved':
            raise Refused(409, 'still showing')
        if kind == 'submission' and photos.having(conn, [post_id]):
            return None
        answers = []
        if kind == 'question':
            answers = [r['id'] for r in conn.execute(
                'delete from qa_answers where question_id = %s returning id', (post_id,))]
            conn.execute("delete from post_reports where kind = 'answer' and post_id = any(%s)",
                         (answers,))
        conn.execute('delete from post_reports where kind = %s and post_id = %s', (kind, post_id))
        conn.execute(f'delete from {table} where id = %s', (post_id,))
    return len(answers)


def delete_post(kind: str, post_id: str) -> int:
    """Delete a hidden post for good; returns how many answers went with it.
    The photo goes before the review, so no file is left without its row."""
    if kind not in TABLES:
        raise Refused(404, 'unknown kind')
    if not 1 <= len(post_id) <= POST_ID_MAX:
        raise Refused(404, 'not found')
    for _ in range(3):  # again if another photo arrived in between
        answers = delete_rows(kind, post_id)
        if answers is not None:
            return answers
        if not photo_store.enabled():
            break
        photo = photos.start_delete(post_id)
        if photo:
            try:
                photos.finish_delete(post_id, photo['file_key'])
            except photo_store.StoreDown:
                break
    raise Refused(503, 'bucket not reachable')


@router.post('/posts/{kind}/{post_id}/delete',
             dependencies=[Depends(require_admin), Depends(require_write)])
def delete(request: Request, kind: str, post_id: str):
    def log(ok: bool, detail: str = '') -> None:
        admin_store.log('delete', ok, kind if kind in TABLES else None, post_id[:POST_ID_MAX],
                        detail=detail, ip_hash=ip_hash(request))
    try:
        answers = delete_post(kind, post_id)
    except Refused as refused:
        status, detail = refused.args
        log(False, detail)
        raise HTTPException(status_code=status, detail=detail)
    log(True)
    return {'deleted': True, 'answers': answers}


# ----------------------------------------------------------------- photos -----
def require_photos():
    if not photo_store.enabled():
        raise HTTPException(status_code=503, detail='Photos not available')
    try:
        yield
    except UndefinedTable:
        raise HTTPException(status_code=503, detail='Photos not available')


def photo_out(r: dict) -> dict:
    names = photos.keys(r['file_key'])
    return {'submissionId': r['submission_id'], 'author': r['name'], 'title': r['title'],
            'text': r['review_text'], 'status': r['status'], 'reviewStatus': r['review_status'],
            'createdAt': iso_dt(r['created_at']),
            'cardUrl': photo_store.signed_url(names['card']),
            'fullUrl': photo_store.signed_url(names['full'])}


def log_photo(request: Request, action: str, ok: bool, submission_id: str, detail: str = '') -> None:
    admin_store.log(action, ok, 'submission', submission_id[:POST_ID_MAX], detail=detail,
                    ip_hash=ip_hash(request))


@router.get('/photos', dependencies=[Depends(require_admin), Depends(require_photos)])
def photo_lists():
    waiting, approved = photos.for_owner()
    return {'waiting': [photo_out(r) for r in waiting],
            'approved': [photo_out(r) for r in approved]}


@router.post('/photos/{submission_id}/approve',
             dependencies=[Depends(require_admin), Depends(require_write), Depends(require_photos)])
def approve_photo(request: Request, submission_id: str):
    found = photos.approve(submission_id)
    log_photo(request, 'photo-approve', found, submission_id, '' if found else 'not found')
    if not found:
        raise HTTPException(status_code=404, detail='Photo not found')
    return {'status': 'approved'}


@router.post('/photos/{submission_id}/delete',
             dependencies=[Depends(require_admin), Depends(require_write), Depends(require_photos)])
def delete_photo(request: Request, submission_id: str):
    row = photos.start_delete(submission_id)
    if row is None:
        raise HTTPException(status_code=404, detail='Photo not found')
    action = 'photo-remove' if row['was_approved'] else 'photo-reject'
    try:
        photos.finish_delete(submission_id, row['file_key'])
    except photo_store.StoreDown:
        log_photo(request, action, False, submission_id, 'bucket not reachable')
        raise HTTPException(status_code=503, detail='Photo hidden but not deleted yet')
    log_photo(request, action, True, submission_id)
    return {'status': 'deleted'}


@router.get('/overview', dependencies=[Depends(require_admin)])
def overview():
    generated_at = datetime.fromtimestamp(now(), timezone.utc)
    with db.pool().connection() as conn:
        return admin_overview.overview(conn, generated_at)


# ------------------------------------------------------- the bot's key -----
def require_bot_key():
    try:
        yield
    except UndefinedTable:  # migrations/2026-12-28_bot_key.sql has not run
        raise HTTPException(status_code=503, detail='Bot key not available')


@router.get('/bot-key', dependencies=[Depends(require_admin), Depends(require_bot_key)])
def bot_key():
    row = bot_notices.key_state()
    used = row and row['last_used_at']
    return {'exists': row is not None, 'createdAt': iso_dt(row['created_at']) if row else None,
            'lastUsedAt': iso_dt(used) if used else None}


@router.post('/bot-key', status_code=201,
             dependencies=[Depends(require_admin), Depends(require_write), Depends(require_bot_key)])
def create_bot_key(request: Request):
    key = bot_notices.create_key()
    admin_store.log('bot-key-create', True, ip_hash=ip_hash(request))
    return {'key': key}


@router.post('/bot-key/revoke',
             dependencies=[Depends(require_admin), Depends(require_write), Depends(require_bot_key)])
def revoke_bot_key(request: Request):
    if not bot_notices.revoke_key():
        raise HTTPException(status_code=404, detail='No key')
    admin_store.log('bot-key-revoke', True, ip_hash=ip_hash(request))
    return {'revoked': True}


@router.get('/log', dependencies=[Depends(require_admin)])
def log_route():
    return [{**row, 'at': iso_dt(row['at'])} for row in admin_store.recent_log(100)]
