"""Tests for the SiswaSpecs API, run against a real Postgres (use dev/test-local.sh
for a throwaway one; never point this at production).

Design rules borrowed from the orchestra collectors:
  * Negative controls matter more than positive ones. A test suite that only
    proves "the happy path works" passes identically whether the defences exist
    or not.
  * Every test cleans up its own rows, so the seed rows stay untouched.

Run:
    dev/test-local.sh
"""
import os
import sys

# Rate limits must be loosened BEFORE main is imported, because the decorators
# read the env at import time. The rate-limit test sets its own tight limit via a
# dedicated app instance instead.
os.environ.setdefault('SISWASPEC_WRITE_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_VOTE_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_READ_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_REPORT_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_ALLOWED_ORIGINS',
                      'https://siswaspecs.com,https://siswaspec.netlify.app,'
                      'http://localhost:8904')

from fastapi.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import main  # noqa: E402

client = TestClient(main.app)

PASS, FAIL = [], []


def check(name, condition, detail=''):
    if condition:
        PASS.append(name)
        print(f'[PASS] {name}' + (f'  -- {detail}' if detail else ''))
    else:
        FAIL.append(name)
        print(f'[FAIL] {name}  -- {detail}')


def cleanup(ids):
    """Remove rows this test run created."""
    if not any(ids.values()):
        return
    with db.pool().connection() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute('delete from post_reports')
            except Exception:
                conn.rollback()
            for aid in ids.get('answers', []):
                cur.execute('delete from qa_answers where id = %s', (aid,))
            for qid in ids.get('questions', []):
                cur.execute('delete from qa_questions where id = %s', (qid,))
            for sid in ids.get('submissions', []):
                cur.execute('delete from laptop_submissions where id = %s', (sid,))


created = {'submissions': [], 'questions': [], 'answers': []}


def seed_counts():
    with db.pool().connection() as conn:
        with conn.cursor() as cur:
            out = {}
            for t in ('laptop_submissions', 'qa_questions', 'qa_answers'):
                cur.execute(f'select count(*) as c from {t} where is_seed')
                out[t] = cur.fetchone()['c']
            return out


# Seed rows are hidden, never deleted: the same count must be there afterwards.
SEED_BEFORE = seed_counts()

VALID_SUB = {
    'name': 'Test Student', 'university': 'Universiti Test',
    'course': 'Sarjana Muda Ujian', 'courseCategory': 'CS',
    'laptopBrand': 'TestBrand', 'laptopModel': 'TestModel-1',
    'cpu': 'Test CPU', 'gpu': None, 'ramGb': 16, 'storageGb': 512,
    'priceRm': 3000, 'rating': 4, 'reviewText': 'Ujian sahaja.',
}
VALID_Q = {
    'questionTitle': 'Soalan untuk dilapor?', 'questionBody': 'Badan ujian.',
    'askedBy': 'Penguji', 'courseTag': 'CS',
}

try:
    # ---------------------------------------------------------------- health
    r = client.get('/health')
    check('health returns ok', r.status_code == 200 and r.json().get('ok') is True,
          f'status={r.status_code}')

    # ----------------------------------------------------------------- reads
    # Sample rows (is_seed) stay in the database but are never served
    # (docs/specs/real-data-only.md in the site repo).
    def seed_ids(table):
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute(f'select id from {table} where is_seed')
                return {row['id'] for row in cur.fetchall()}

    seed_subs = seed_ids('laptop_submissions')
    seed_qs = seed_ids('qa_questions')
    seed_as = seed_ids('qa_answers')
    check('seed rows are still in the database (nothing deleted)',
          len(seed_subs) > 0 and len(seed_qs) > 0,
          f'subs={len(seed_subs)} questions={len(seed_qs)} answers={len(seed_as)}')

    r = client.get('/api/submissions')
    subs = r.json() if r.status_code == 200 else []
    check('GET /api/submissions returns 200', r.status_code == 200, f'status={r.status_code}')
    check('GET /api/submissions never returns a seed row',
          not any(s['isSeed'] for s in subs) and not ({s['id'] for s in subs} & seed_subs),
          f'count={len(subs)}')

    r = client.get('/api/qa')
    qa = r.json() if r.status_code == 200 else []
    check('GET /api/qa never returns a seed question',
          r.status_code == 200 and not any(q['isSeed'] for q in qa)
          and not ({q['id'] for q in qa} & seed_qs), f'count={len(qa)}')
    answer_ids = {a['id'] for q in qa for a in q['answers']}
    check('GET /api/qa never returns a seed answer', not (answer_ids & seed_as),
          f'answers={len(answer_ids)}')

    r = client.get('/api/tips')
    check('GET /api/tips returns 6', r.status_code == 200 and len(r.json()) == 6,
          f'count={len(r.json()) if r.status_code == 200 else "err"}')

    r = client.get('/api/course-requirements')
    reqs = {x['category']: x for x in r.json()} if r.status_code == 200 else {}
    check('GET /api/course-requirements returns 8',
          len(reqs) == 8, f'categories={sorted(reqs)}')
    check('original 4 categories still present',
          {'CS', 'Engineering', 'Art-Design', 'Business-Humanities'} <= set(reqs),
          f'categories={sorted(reqs)}')
    # Backward compatibility: v1 fields and minimums unchanged, except the
    # owner-approved Art-Design GPU change (no discrete GPU required).
    v1 = {'CS': (16, False, 512), 'Engineering': (16, True, 512),
          'Art-Design': (16, False, 512), 'Business-Humanities': (8, False, 256)}
    v1_ok = all(
        cat in reqs and (reqs[cat]['minRamGb'], reqs[cat]['needsDiscreteGpu'],
                         reqs[cat]['minStorageGb']) == vals
        and isinstance(reqs[cat]['description'], str)
        for cat, vals in v1.items())
    check('original 4 minimums as approved', v1_ok)
    os_names = {'windows', 'macos', 'chromeos', 'linux'}
    v2_ok = bool(reqs) and all(
        x['typicalSoftware'] and x['sourceUrls']
        and x['supportedOs'] and set(x['supportedOs']) <= os_names
        for x in reqs.values())
    check('every category has software, valid OS list and sources', v2_ok)
    check('Windows-only categories exclude macOS',
          all(reqs.get(c, {}).get('supportedOs') == ['windows']
              for c in ('Engineering', 'Architecture')),
          f"eng={reqs.get('Engineering', {}).get('supportedOs')}")

    # ---------------------------------------------------------------- create
    r = client.post('/api/submissions', json=VALID_SUB)
    ok = r.status_code == 201
    if ok:
        created['submissions'].append(r.json()['id'])
    check('POST /api/submissions creates a row', ok, f'status={r.status_code}')

    if ok:
        new_id = r.json()['id']
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute('select is_seed, status, helpful_count '
                            'from laptop_submissions where id = %s', (new_id,))
                row = cur.fetchone()
        check('new row has is_seed=false', row and row['is_seed'] is False,
              f'is_seed={row["is_seed"] if row else None}')
        listed = [x for x in client.get('/api/submissions').json() if x['id'] == new_id]
        check('a new review is listed, with camelCase keys',
              bool(listed) and 'courseCategory' in listed[0] and 'course_category' not in listed[0],
              f'listed={bool(listed)}')
        check("new row has status='approved'", row and row['status'] == 'approved',
              f'status={row["status"] if row else None}')

    # -------------------------------------------------- is_seed not forgeable
    forged = dict(VALID_SUB, is_seed=True, status='pending')
    r = client.post('/api/submissions', json=forged)
    if r.status_code == 201:
        fid = r.json()['id']
        created['submissions'].append(fid)
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute('select is_seed, status from laptop_submissions where id = %s',
                            (fid,))
                row = cur.fetchone()
        check('is_seed cannot be forged via request body',
              row and row['is_seed'] is False and row['status'] == 'approved',
              f'is_seed={row["is_seed"]} status={row["status"]}')
    else:
        check('is_seed cannot be forged via request body', False,
              f'unexpected status={r.status_code}')

    # ------------------------------------------------------ validation (422)
    bad_cases = [
        ('rating=9', dict(VALID_SUB, rating=9)),
        ('rating=0', dict(VALID_SUB, rating=0)),
        ('bad category', dict(VALID_SUB, courseCategory='Nope')),
        ('ramGb=1', dict(VALID_SUB, ramGb=1)),
        ('priceRm=10', dict(VALID_SUB, priceRm=10)),
        ('blank name', dict(VALID_SUB, name='   ')),
        ('name too long', dict(VALID_SUB, name='x' * 61)),
        ('review too long', dict(VALID_SUB, reviewText='x' * 2001)),
        ('missing field', {k: v for k, v in VALID_SUB.items() if k != 'rating'}),
    ]
    rejected = 0
    for label, payload in bad_cases:
        rr = client.post('/api/submissions', json=payload)
        if rr.status_code in (400, 422):
            rejected += 1
        else:
            print(f'    !! {label} was ACCEPTED (status={rr.status_code})')
            if rr.status_code == 201:
                created['submissions'].append(rr.json()['id'])
    check('all 9 invalid payloads rejected', rejected == len(bad_cases),
          f'{rejected}/{len(bad_cases)} rejected')

    # ------------------------------------------ every category can be reviewed
    # The site's Kongsi select offers every course_requirements category, so a
    # review in each one must be accepted end to end: by the request model AND
    # by the database (this also catches a CHECK constraint left on 4 values).
    cats = [c['category'] for c in client.get('/api/course-requirements').json()]
    accepted = []
    for cat in cats:
        rr = client.post('/api/submissions', json=dict(VALID_SUB, courseCategory=cat))
        if rr.status_code == 201:
            created['submissions'].append(rr.json()['id'])
            accepted.append(cat)
        else:
            print(f'    !! {cat} was REJECTED (status={rr.status_code})')
    check('a review is accepted in every course_requirements category',
          len(cats) == 8 and accepted == cats, f'{len(accepted)}/{len(cats)} accepted: {cats}')

    # "Lain-lain" on the site: a course that fits none of the 8 is stored as
    # Other. It has no laptop needs, so it is NOT a course_requirements row.
    rr = client.post('/api/submissions', json=dict(VALID_SUB, courseCategory='Other'))
    if rr.status_code == 201:
        created['submissions'].append(rr.json()['id'])
    check('a review in Other is accepted (model and database)', rr.status_code == 201,
          f'status={rr.status_code} {rr.text[:120]}')
    check('Other has no course_requirements row', 'Other' not in cats, f'{cats}')

    # ------------------------------------------------------------- honeypot
    before = len(client.get('/api/submissions').json())
    r = client.post('/api/submissions', json=dict(VALID_SUB, website='http://spam.example'))
    after = len(client.get('/api/submissions').json())
    check('honeypot returns success but writes nothing',
          r.status_code == 201 and after == before,
          f'before={before} after={after} status={r.status_code}')

    # ------------------------------------------------------------ Q&A writes
    r = client.post('/api/qa/questions', json={
        'questionTitle': 'Ujian soalan?', 'questionBody': 'Badan ujian.',
        'askedBy': 'Penguji', 'courseTag': 'CS',
    })
    qok = r.status_code == 201
    qid = r.json()['id'] if qok else None
    if qok:
        created['questions'].append(qid)
    check('POST /api/qa/questions creates a question', qok, f'status={r.status_code}')

    if qok:
        r = client.post(f'/api/qa/{qid}/answers', json={
            'answerBody': 'Jawapan ujian.', 'answeredBy': 'Penjawab',
        })
        aok = r.status_code == 201
        if aok:
            created['answers'].append(r.json()['id'])
        check('POST answer to existing question works', aok, f'status={r.status_code}')

    r = client.post('/api/qa/does-not-exist-at-all/answers', json={
        'answerBody': 'Jawapan hantu.', 'answeredBy': 'Hantu',
    })
    check('answer to nonexistent question returns 404', r.status_code == 404,
          f'status={r.status_code}')

    # -------------------------------------------------------------- helpful
    if created['submissions']:
        target = created['submissions'][0]
        r = client.post(f'/api/submissions/{target}/helpful')
        check('helpful increments', r.status_code == 200 and r.json()['helpfulCount'] == 1,
              f'body={r.json() if r.status_code == 200 else r.status_code}')
        # The site un-votes locally and may send the vote again; that must not
        # count twice, and must not look like an error (the site rolls back
        # and shows a toast on any non-2xx).
        r = client.post(f'/api/submissions/{target}/helpful')
        check('a repeat vote from the same visitor is not counted again',
              r.status_code == 200 and r.json()['helpfulCount'] == 1,
              f'body={r.json() if r.status_code == 200 else r.status_code}')
        r = client.post(f'/api/submissions/{target}/helpful',
                        headers={'X-Forwarded-For': '192.0.2.77'})
        check('a vote from another visitor still counts',
              r.status_code == 200 and r.json()['helpfulCount'] == 2,
              f'body={r.json() if r.status_code == 200 else r.status_code}')
    r = client.post('/api/submissions/nope-not-real/helpful')
    check('helpful on missing submission returns 404', r.status_code == 404,
          f'status={r.status_code}')
    if seed_subs:
        r = client.post(f'/api/submissions/{next(iter(seed_subs))}/helpful')
        check('helpful on a hidden seed review returns 404', r.status_code == 404,
              f'status={r.status_code}')
    if seed_qs:
        r = client.post(f'/api/qa/{next(iter(seed_qs))}/answers', json={
            'answerBody': 'Jawapan kepada soalan tersembunyi.', 'answeredBy': 'Penguji',
        })
        if r.status_code == 201:
            created['answers'].append(r.json()['id'])
        check('answer to a hidden seed question returns 404', r.status_code == 404,
              f'status={r.status_code}')

    # ---------------------------------------------------------------- report
    # "Laporkan" (audit 2026-12-12): one report per visitor per post; the
    # third visitor's report hides the post (status pending) until the owner
    # restores it. The visitor is stored as a salted hash, never the IP.
    def fresh_submission():
        rr = client.post('/api/submissions', json=VALID_SUB)
        created['submissions'].append(rr.json()['id'])
        return rr.json()['id']

    def status_of(table, pid):
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute(f'select status from {table} where id = %s', (pid,))
                return cur.fetchone()['status']

    def report_rows(kind, pid):
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute('select reporter from post_reports where kind = %s and post_id = %s', (kind, pid))
                return [r['reporter'] for r in cur.fetchall()]

    rep = fresh_submission()
    r1 = client.post(f'/api/submissions/{rep}/report', headers={'X-Forwarded-For': '192.0.2.101'})
    check('a report is accepted', r1.status_code == 200 and r1.json() == {'reported': True, 'hidden': False},
          f'status={r1.status_code} body={r1.text[:80]}')
    r2 = client.post(f'/api/submissions/{rep}/report', headers={'X-Forwarded-For': '192.0.2.101'})
    check('a repeat report from the same visitor is not counted again',
          r2.status_code == 200 and len(report_rows('submission', rep)) == 1,
          f'status={r2.status_code} rows={len(report_rows("submission", rep))}')
    rows = report_rows('submission', rep)
    check('the reporter is stored as a hash, never the IP',
          rows and '192.0.2' not in rows[0] and len(rows[0]) == 32, f'reporter={rows[:1]}')
    client.post(f'/api/submissions/{rep}/report', headers={'X-Forwarded-For': '192.0.2.102'})
    check('two reports do not hide a review', status_of('laptop_submissions', rep) == 'approved')
    r3 = client.post(f'/api/submissions/{rep}/report', headers={'X-Forwarded-For': '192.0.2.103'})
    check('the third visitor hides the review',
          r3.status_code == 200 and r3.json()['hidden'] is True and status_of('laptop_submissions', rep) == 'pending',
          f'body={r3.text[:80]} status={status_of("laptop_submissions", rep)}')
    listed = [x['id'] for x in client.get('/api/submissions').json()]
    check('a hidden review is no longer served', rep not in listed)
    r4 = client.post(f'/api/submissions/{rep}/report', headers={'X-Forwarded-For': '192.0.2.104'})
    check('reporting a hidden review returns 404', r4.status_code == 404, f'status={r4.status_code}')
    r = client.post('/api/submissions/nope-not-real/report')
    check('reporting a missing review returns 404', r.status_code == 404, f'status={r.status_code}')
    if seed_subs:
        r = client.post(f'/api/submissions/{next(iter(seed_subs))}/report')
        check('reporting a hidden seed review returns 404', r.status_code == 404, f'status={r.status_code}')

    rq = client.post('/api/qa/questions', json=VALID_Q)
    qid = rq.json()['id']
    created['questions'].append(qid)
    ra = client.post(f'/api/qa/{qid}/answers', json={'answerBody': 'Jawapan untuk dilapor.', 'answeredBy': 'Penguji'})
    aid = ra.json()['id']
    created['answers'].append(aid)
    for i in range(3):
        last_a = client.post(f'/api/qa/answers/{aid}/report', headers={'X-Forwarded-For': f'192.0.2.{110 + i}'})
    check('three reports hide an answer',
          last_a.status_code == 200 and last_a.json()['hidden'] is True and status_of('qa_answers', aid) == 'pending',
          f'body={last_a.text[:80]}')
    qa = {q['id']: q for q in client.get('/api/qa').json()}
    check('the hidden answer is no longer served, its question still is',
          qid in qa and all(a['id'] != aid for a in qa[qid].get('answers', [])), f'question listed={qid in qa}')
    for i in range(3):
        last_q = client.post(f'/api/qa/{qid}/report', headers={'X-Forwarded-For': f'192.0.2.{120 + i}'})
    check('three reports hide a question',
          last_q.status_code == 200 and last_q.json()['hidden'] is True and status_of('qa_questions', qid) == 'pending',
          f'body={last_q.text[:80]}')
    check('the hidden question is no longer served', qid not in {q['id'] for q in client.get('/api/qa').json()})

    # Before the owner runs the migration, reporting answers 503, not a crash.
    with db.pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute('alter table post_reports rename to post_reports_hidden_for_test')
    try:
        r = client.post(f'/api/submissions/{fresh_submission()}/report')
        check('without the reports table, a report returns 503', r.status_code == 503, f'status={r.status_code}')
    finally:
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.execute('alter table post_reports_hidden_for_test rename to post_reports')

    # ------------------------------------------------------------------ CORS
    r = client.options('/api/submissions', headers={
        'Origin': 'https://siswaspec.netlify.app',
        'Access-Control-Request-Method': 'POST',
    })
    allowed = r.headers.get('access-control-allow-origin')
    check('CORS allows the Netlify origin',
          allowed == 'https://siswaspec.netlify.app', f'header={allowed}')

    r = client.options('/api/submissions', headers={
        'Origin': 'https://siswaspecs.com',
        'Access-Control-Request-Method': 'POST',
    })
    allowed = r.headers.get('access-control-allow-origin')
    check('CORS allows the siswaspecs.com origin',
          allowed == 'https://siswaspecs.com', f'header={allowed}')

    r = client.options('/api/submissions', headers={
        'Origin': 'https://evil.example',
        'Access-Control-Request-Method': 'POST',
    })
    denied = r.headers.get('access-control-allow-origin')
    check('CORS does NOT echo a foreign origin', denied != 'https://evil.example',
          f'header={denied}')

    # ------------------------------------------------------------ rate limit
    # Separate app instance with a deliberately tiny limit, since main's limits
    # were loosened at import time for the other tests.
    os.environ['SISWASPEC_WRITE_LIMIT'] = '3/minute'
    for mod in ('main',):
        sys.modules.pop(mod, None)
    import main as main_rl  # noqa: E402
    rl_client = TestClient(main_rl.app)
    statuses = []
    for i in range(6):
        rr = rl_client.post('/api/submissions', json=VALID_SUB)
        statuses.append(rr.status_code)
        if rr.status_code == 201:
            created['submissions'].append(rr.json()['id'])
    check('rate limit blocks a burst', 429 in statuses,
          f'statuses={statuses}')

    # --------------------------------------------------------- no doc surface
    for path in ('/docs', '/redoc', '/openapi.json'):
        rr = client.get(path)
        check(f'{path} is not exposed', rr.status_code == 404,
              f'status={rr.status_code}')

    # --------------------------------------------- global limit vs XFF spoof
    # The per-IP limit reads the leftmost X-Forwarded-For, which a client can
    # supply. The global cap must hold even when the per-IP bucket is defeated,
    # so this rotates a fake IP on EVERY request -- the exact bypass the global
    # limit exists to survive. Uses TestClient, so no real proxy interferes and
    # the spoof genuinely reaches client_ip().
    os.environ['SISWASPEC_WRITE_LIMIT'] = '1000/minute'
    os.environ['SISWASPEC_GLOBAL_WRITE_LIMIT'] = '4/minute'
    for mod in ('main',):
        sys.modules.pop(mod, None)
    import main as main_gl  # noqa: E402
    gl_client = TestClient(main_gl.app)
    gl_statuses = []
    for i in range(8):
        rr = gl_client.post('/api/submissions', json=VALID_SUB,
                            headers={'X-Forwarded-For': f'198.51.100.{i + 1}'})
        gl_statuses.append(rr.status_code)
        if rr.status_code == 201:
            created['submissions'].append(rr.json()['id'])
    check('global cap holds despite a rotating spoofed XFF',
          429 in gl_statuses and gl_statuses.count(201) <= 4,
          f'statuses={gl_statuses}')

    # Control: prove the spoof really does defeat the PER-IP limit, so the test
    # above is meaningful rather than accidentally passing.
    os.environ['SISWASPEC_WRITE_LIMIT'] = '2/minute'
    os.environ['SISWASPEC_GLOBAL_WRITE_LIMIT'] = '1000/minute'
    for mod in ('main',):
        sys.modules.pop(mod, None)
    import main as main_pi  # noqa: E402
    pi_client = TestClient(main_pi.app)
    pi_spoofed = []
    for i in range(6):
        rr = pi_client.post('/api/submissions', json=VALID_SUB,
                            headers={'X-Forwarded-For': f'203.0.113.{i + 50}'})
        pi_spoofed.append(rr.status_code)
        if rr.status_code == 201:
            created['submissions'].append(rr.json()['id'])
    check('per-IP limit IS defeated by a rotating XFF (why the global cap exists)',
          429 not in pi_spoofed, f'statuses={pi_spoofed}')

    # ------------------------------------------- global vote cap vs XFF spoof
    # Votes had only a per-IP limit, so a rotating fake IP could pump one
    # review's count without end. The global vote cap reads no header.
    os.environ['SISWASPEC_GLOBAL_VOTE_LIMIT'] = '3/minute'
    for mod in ('main',):
        sys.modules.pop(mod, None)
    import main as main_gv  # noqa: E402
    gv_client = TestClient(main_gv.app)
    vote_target = created['submissions'][1]
    gv_statuses = [gv_client.post(f'/api/submissions/{vote_target}/helpful',
                                  headers={'X-Forwarded-For': f'198.51.100.{i + 100}'}).status_code
                   for i in range(6)]
    check('global vote cap holds despite a rotating spoofed XFF',
          gv_statuses.count(200) == 3 and 429 in gv_statuses, f'statuses={gv_statuses}')

    # ----------------------------------------- global report cap vs XFF spoof
    os.environ['SISWASPEC_GLOBAL_REPORT_LIMIT'] = '3/minute'
    for mod in ('main',):
        sys.modules.pop(mod, None)
    import main as main_gr  # noqa: E402
    gr_client = TestClient(main_gr.app)
    gr_statuses = [gr_client.post('/api/submissions/nope-not-real/report',
                                  headers={'X-Forwarded-For': f'198.51.100.{i + 150}'}).status_code
                   for i in range(6)]
    check('global report cap holds despite a rotating spoofed XFF',
          gr_statuses[:3] == [404] * 3 and 429 in gr_statuses[3:], f'statuses={gr_statuses}')
    os.environ['SISWASPEC_GLOBAL_REPORT_LIMIT'] = '1000/minute'
    os.environ['SISWASPEC_REPORT_LIMIT'] = '2/minute'
    for mod in ('main',):
        sys.modules.pop(mod, None)
    import main as main_pr  # noqa: E402
    pr_client = TestClient(main_pr.app)
    pr_statuses = [pr_client.post('/api/submissions/nope-not-real/report',
                                  headers={'X-Forwarded-For': '192.0.2.200'}).status_code for _ in range(4)]
    check('reports are rate limited per visitor', pr_statuses == [404, 404, 429, 429], f'statuses={pr_statuses}')
    os.environ['SISWASPEC_REPORT_LIMIT'] = '1000/minute'

    # -------------------------------------------------------- read rate limit
    # Reads had no limit, so one client could keep the small DB pool busy for
    # every visitor (site audit, 2026-12-08). Per visitor only: a global read
    # cap would let one client block reads for everyone.
    os.environ['SISWASPEC_READ_LIMIT'] = '3/minute'
    for mod in ('main',):
        sys.modules.pop(mod, None)
    import main as main_rd  # noqa: E402
    rd_client = TestClient(main_rd.app)
    for path in ('/api/submissions', '/api/qa', '/api/tips', '/api/course-requirements'):
        rd = [rd_client.get(path, headers={'X-Forwarded-For': '192.0.2.10'}).status_code for _ in range(5)]
        check(f'GET {path} is rate limited per visitor', rd[:3] == [200] * 3 and rd[3:] == [429, 429],
              f'statuses={rd}')
    other = rd_client.get('/api/tips', headers={'X-Forwarded-For': '192.0.2.11'}).status_code
    check('another visitor can still read', other == 200, f'status={other}')
    hl = [rd_client.get('/health', headers={'X-Forwarded-For': '192.0.2.10'}).status_code for _ in range(5)]
    check('/health is not rate limited (Railway health check)', hl == [200] * 5, f'statuses={hl}')
    os.environ['SISWASPEC_READ_LIMIT'] = '1000/minute'

    # ------------------------- one visitor cannot spend everyone's allowance
    # Requests refused by the per-visitor limit must not count towards the
    # global one, or a single visitor could block writes for every student.
    for kind in ('WRITE', 'VOTE', 'REPORT'):
        os.environ[f'SISWASPEC_{kind}_LIMIT'] = '2/minute'
        os.environ[f'SISWASPEC_GLOBAL_{kind}_LIMIT'] = '4/minute'
    sys.modules.pop('main', None)
    import main as main_one  # noqa: E402
    one_client = TestClient(main_one.app)
    # The honeypot answers 201 and unknown ids 404, so nothing is saved.
    for path, body, ok in (
        ('/api/submissions', {**VALID_SUB, 'website': 'bot'}, 201),
        ('/api/qa/questions', {'questionTitle': 'T', 'questionBody': 'B', 'askedBy': 'A',
                               'website': 'bot'}, 201),
        ('/api/qa/nope-not-real/answers', {'answerBody': 'B', 'answeredBy': 'A',
                                           'website': 'bot'}, 201),
        ('/api/submissions/nope-not-real/helpful', None, 404),
        ('/api/submissions/nope-not-real/report', None, 404),
        ('/api/qa/answers/nope-not-real/report', None, 404),
        ('/api/qa/nope-not-real/report', None, 404),
    ):
        main_one.limiter.reset()  # the write and report caps are shared between paths
        greedy, other = ([one_client.post(path, json=body, headers={'X-Forwarded-For': ip}).status_code
                          for _ in range(n)] for ip, n in (('192.0.2.20', 10), ('192.0.2.21', 1)))
        check(f'POST {path}: one visitor cannot block another',
              greedy == [ok] * 2 + [429] * 8 and other == [ok], f'greedy={greedy} other={other}')
    for kind in ('WRITE', 'VOTE', 'REPORT'):
        for name in (f'SISWASPEC_{kind}_LIMIT', f'SISWASPEC_GLOBAL_{kind}_LIMIT'):
            os.environ[name] = '1000/minute'

finally:
    cleanup(created)
    print(f'\ncleaned up: {sum(len(v) for v in created.values())} rows')
    with db.pool().connection() as conn:
        with conn.cursor() as cur:
            counts = {}
            for t in ('laptop_submissions', 'qa_questions', 'qa_answers'):
                cur.execute(f'select count(*) filter (where is_seed) as seed, count(*) as total from {t}')
                counts[t] = cur.fetchone()
    print('post-test counts: ' + ' '.join(f"{t}={c['total']} (seed {c['seed']})" for t, c in counts.items()))
    restored = {t: c['seed'] for t, c in counts.items()} == SEED_BEFORE
    print('seed data intact:', 'YES' if restored else 'NO -- INVESTIGATE')
    if not restored:
        FAIL.append('cleanup left the DB dirty')

print(f'\n{len(PASS)}/{len(PASS) + len(FAIL)} checks passed')
if FAIL:
    print('FAILED:')
    for f in FAIL:
        print('  -', f)
    sys.exit(1)
