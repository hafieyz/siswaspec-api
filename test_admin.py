"""Tests for admin_store (database). Run through dev/test-local.sh, never
against production."""
import base64
import os
import re
import secrets
import threading
from pathlib import Path

# Same defaults as test_api.py, set BEFORE main or db is imported (the rate
# limit decorators read the env at import time).
os.environ.setdefault('SISWASPEC_WRITE_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_VOTE_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_READ_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_REPORT_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_ADMIN_LOGIN_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_BOT_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_PHOTO_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_GLOBAL_PHOTO_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_ALLOWED_ORIGINS',
                      'https://siswaspecs.com,https://siswaspec.netlify.app,'
                      'http://localhost:8904')

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import admin  # noqa: E402
import admin_store  # noqa: E402
import db  # noqa: E402
import main  # noqa: E402
from admin_auth import hash_password, recovery_hash, totp  # noqa: E402

T = 1_800_000_000.0


def migrate_from(sql):
    """Run a migration again, twice, and then the later ones: each has its own list
    of log actions, and the newest must be the one that stays."""
    with db.pool().connection() as conn:
        for path in [sql, *sorted(p for p in map(str, Path('migrations').glob('*.sql')) if p >= str(sql))]:
            conn.execute(Path(path).read_text())


@pytest.fixture(scope='session', autouse=True)
def close_pool():
    yield
    db.pool().close()  # avoids psycopg's noisy shutdown warning


@pytest.fixture(autouse=True)
def clean():
    with db.pool().connection() as conn:
        conn.execute('truncate admin_log, admin_used_recovery')
        conn.execute('update admin_state set failures = 0, locked_until = null, '
                     'last_step = 0 where id = 1')
    yield


def test_lockout_after_five():
    for _ in range(4):
        admin_store.record_failure(T)
    assert admin_store.locked_until(T) is None
    admin_store.record_failure(T)
    assert admin_store.locked_until(T) == T + 900
    assert admin_store.locked_until(T + 901) is None


def test_failures_counted_exactly():
    threads = [threading.Thread(target=admin_store.record_failure, args=(T,))
               for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert admin_store.locked_until(T) == T + 900


def test_success_resets_count():
    for _ in range(4):
        admin_store.record_failure(T)
    admin_store.record_success()
    admin_store.record_failure(T)
    assert admin_store.locked_until(T) is None


def test_step_used_once():
    assert admin_store.claim_step(100) is True
    assert admin_store.claim_step(100) is False
    assert admin_store.claim_step(99) is False
    assert admin_store.claim_step(101) is True


def test_recovery_once():
    h = 'a' * 64
    assert admin_store.claim_recovery(h) is True
    assert admin_store.claim_recovery(h) is False


def test_log_roundtrip():
    admin_store.log('hide', True, 'submission', 's1')
    row = admin_store.recent_log()[0]
    assert row['action'] == 'hide' and row['ok'] is True
    assert row['kind'] == 'submission' and row['postId'] == 's1'


def test_long_detail_truncated():
    admin_store.log('login', False, detail='x' * 500)
    assert len(admin_store.recent_log()[0]['detail']) == 200


# ------------------------------------------------------------ routes -----
# Every secret here is made up in the test; none is a real value.
PASSWORD = 'test-pass-1234'
H = {'X-Admin': '1', 'Origin': 'https://siswaspecs.com'}


@pytest.fixture(scope='session')
def password_hash():
    return hash_password(PASSWORD)  # scrypt is slow; hash once


@pytest.fixture
def env(monkeypatch, password_hash):
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    recovery = [f'{secrets.token_hex(2)}-{secrets.token_hex(2)}' for _ in range(2)]
    values = {
        'ADMIN_PASSWORD_HASH': password_hash,
        'ADMIN_TOTP_SECRET': secret,
        'ADMIN_RECOVERY_HASHES': ','.join(recovery_hash(c) for c in recovery),
        'ADMIN_SESSION_KEY': secrets.token_hex(32),
    }
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    clock = {'t': T}
    monkeypatch.setattr(admin, 'now', lambda: clock['t'])
    return {'secret': secret, 'recovery': recovery, 'clock': clock}


@pytest.fixture
def client():
    # https base URL, or the Secure cookie is never sent back.
    return TestClient(main.app, base_url='https://testserver')


def code_at(env, offset=0):
    return totp(env['secret'], int(env['clock']['t'] // 30) + offset)


def login(client, password=PASSWORD, code='000000', headers=H):
    return client.post('/admin-api/login', json={'password': password, 'code': code},
                       headers=headers)


def test_unconfigured_503(client, env, monkeypatch):
    monkeypatch.delenv('ADMIN_TOTP_SECRET')
    for r in (client.get('/admin-api/session'),
              login(client, code=code_at(env)),
              client.post('/admin-api/logout', headers=H)):
        assert r.status_code == 503
        assert r.json() == {'detail': 'Admin not configured'}
    monkeypatch.setenv('ADMIN_TOTP_SECRET', '')
    assert client.get('/admin-api/session').status_code == 503
    assert client.get('/api/submissions').status_code == 200


def test_login_ok_then_session(client, env):
    assert client.get('/admin-api/session').status_code == 401
    r = login(client, code=code_at(env))
    assert r.status_code == 204
    cookie = r.headers['set-cookie']
    for part in ('__Host-ss_admin=', 'HttpOnly', 'Secure', 'SameSite=strict', 'Path=/',
                 'Max-Age=28800'):
        assert part in cookie
    assert 'Domain' not in cookie
    s = client.get('/admin-api/session')
    assert s.status_code == 200
    assert s.json() == {'expiresAt': '2027-01-15T16:00:00Z'}  # T + 8 h


def test_wrong_password_and_wrong_code_same_401(client, env):
    bad_pw = login(client, password='not-the-password', code=code_at(env))
    wrong = f'{(int(code_at(env)) + 1) % 10**6:06d}'
    bad_code = login(client, code=wrong)
    bad_format = login(client, code='abc')
    for r in (bad_pw, bad_code, bad_format):
        assert r.status_code == 401
        assert r.json() == {'detail': 'Wrong password or code'}
    assert 'set-cookie' not in bad_pw.headers


def test_wrong_password_does_not_burn_code(client, env):
    code = code_at(env)
    assert login(client, password='not-the-password', code=code).status_code == 401
    assert login(client, code=code).status_code == 204


def test_code_reuse_refused(client, env):
    code = code_at(env)
    assert login(client, code=code).status_code == 204
    r = login(client, code=code)
    assert r.status_code == 401
    assert r.json() == {'detail': 'Wrong password or code'}


def test_previous_step_accepted(client, env):
    assert login(client, code=code_at(env, -1)).status_code == 204


def test_recovery_code_once(client, env):
    code = env['recovery'][0]
    assert login(client, code=code).status_code == 204
    r = login(client, code=code)
    assert r.status_code == 401
    assert r.json() == {'detail': 'Wrong password or code'}
    assert login(client, code='zzzz-zzzz').status_code == 401
    assert login(client, code=env['recovery'][1]).status_code == 204


def test_recovery_code_any_case_once(client, env, monkeypatch):
    # The setup script prints lowercase codes; phone keyboards may capitalise them.
    code = 'abcd-wx23'
    monkeypatch.setenv('ADMIN_RECOVERY_HASHES', recovery_hash(code))
    assert login(client, code='ABCD-WX23').status_code == 204
    r = login(client, code=code)
    assert r.status_code == 401
    assert r.json() == {'detail': 'Wrong password or code'}


def test_wrong_password_does_not_burn_recovery(client, env):
    code = env['recovery'][0]
    assert login(client, password='not-the-password', code=code).status_code == 401
    assert login(client, code=code).status_code == 204


def test_lockout_429(client, env):
    for _ in range(5):
        assert login(client, password='not-the-password', code=code_at(env)).status_code == 401
    r = login(client, code=code_at(env))
    assert r.status_code == 429
    assert r.json() == {'detail': 'Locked', 'until': '2027-01-15T08:15:00Z'}  # T + 900 s
    env['clock']['t'] += 901
    assert login(client, code=code_at(env)).status_code == 204


def test_session_expires(client, env):
    assert login(client, code=code_at(env)).status_code == 204
    env['clock']['t'] += 8 * 3600
    assert client.get('/admin-api/session').status_code == 200
    env['clock']['t'] += 1
    r = client.get('/admin-api/session')
    assert r.status_code == 401


def test_session_key_change_signs_out(client, env, monkeypatch):
    assert login(client, code=code_at(env)).status_code == 204
    monkeypatch.setenv('ADMIN_SESSION_KEY', secrets.token_hex(32))
    assert client.get('/admin-api/session').status_code == 401


def test_forged_cookie_refused(client, env):
    client.cookies.set('__Host-ss_admin', f'{int(T) + 3600}.{"0" * 64}')
    assert client.get('/admin-api/session').status_code == 401


def test_write_needs_header_and_origin(client, env):
    code = code_at(env)
    assert login(client, code=code, headers={'Origin': H['Origin']}).status_code == 403
    assert login(client, code=code,
                 headers={'X-Admin': '1', 'Origin': 'https://evil.example'}).status_code == 403
    assert login(client, code=code, headers={'X-Admin': '1'}).status_code == 403
    assert login(client, code=code, headers={'X-Admin': 'yes', 'Origin': H['Origin']}).status_code == 403
    assert client.post('/admin-api/logout', headers={'Origin': H['Origin']}).status_code == 403
    # The refused attempts did not use up the code.
    assert login(client, code=code).status_code == 204


def test_logout_clears(client, env):
    assert login(client, code=code_at(env)).status_code == 204
    r = client.post('/admin-api/logout', headers=H)
    assert r.status_code == 204
    cookie = r.headers['set-cookie']
    for part in ('__Host-ss_admin=', 'Max-Age=0', 'HttpOnly', 'Secure', 'SameSite=strict',
                 'Path=/'):
        assert part in cookie
    assert client.get('/admin-api/session').status_code == 401


def test_login_logged(client, env):
    assert login(client, password='not-the-password', code=code_at(env)).status_code == 401
    assert login(client, code=code_at(env)).status_code == 204
    assert client.post('/admin-api/logout', headers=H).status_code == 204
    rows = admin_store.recent_log()
    assert [(r['action'], r['ok']) for r in rows] == [
        ('logout', True), ('login', True), ('login', False)]
    with db.pool().connection() as conn:
        hashes = {r['ip_hash'] for r in conn.execute('select ip_hash from admin_log').fetchall()}
    assert len(hashes) == 1
    (h,) = hashes
    assert len(h) == 32 and 'testclient' not in h


def test_login_body_limits(client, env):
    assert login(client, password='x' * 201, code=code_at(env)).status_code == 422
    assert login(client, code='1' * 21).status_code == 422


def test_login_rate_limited_per_ip(client, env, monkeypatch):
    monkeypatch.setenv('SISWASPEC_ADMIN_LOGIN_LIMIT', '2/minute')
    ip = {**H, 'X-Forwarded-For': '192.0.2.77'}
    codes = [login(client, password='nope', headers=ip).status_code for _ in range(3)]
    assert codes == [401, 401, 429]
    other = {**H, 'X-Forwarded-For': '192.0.2.78'}
    assert login(client, code=code_at(env), headers=other).status_code == 204


def test_concurrent_wrong_logins_lock_after_five(client, env, monkeypatch):
    # Review Focus 4: parallel attempts must not slip past the lock check.
    reached = []
    real_verify = admin.verify_password

    def counting_verify(password, stored):
        reached.append(1)
        return real_verify(password, stored)

    monkeypatch.setattr(admin, 'verify_password', counting_verify)
    statuses = []
    barrier = threading.Barrier(10)

    def attempt():
        c = TestClient(main.app, base_url='https://testserver')
        barrier.wait()
        statuses.append(login(c, password='not-the-password', code=code_at(env)).status_code)

    threads = [threading.Thread(target=attempt) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(reached) <= 5
    assert sorted(statuses) == [401] * 5 + [429] * 5
    assert login(client, code=code_at(env)).status_code == 429
    env['clock']['t'] += 901
    assert login(client, code=code_at(env)).status_code == 204


# ------------------------------------------------------- moderation -----
REPORTER = 'r' * 16  # post_reports.reporter needs 16-64 chars


@pytest.fixture
def posts():
    """Insert this test's own rows (ids prefixed adm-test-); remove them after."""
    made = {'submission': [], 'question': [], 'answer': []}
    seq = iter(range(1000))

    def submission(status='approved', created_at=None):
        sid = f'adm-test-s{next(seq)}-{secrets.token_hex(4)}'
        with db.pool().connection() as conn:
            conn.execute(
                'insert into laptop_submissions (id, name, university, course, '
                'course_category, laptop_brand, laptop_model, ram_gb, storage_gb, '
                'price_rm, rating, review_text, status, created_at) values '
                "(%s, 'Aina', 'UM', 'CS', 'CS', 'Acer', 'Swift 3', 16, 512, 3000, 4, "
                "'Bagus.', %s, coalesce(%s, now()))",
                (sid, status, created_at))
        made['submission'].append(sid)
        return sid

    def question(status='approved'):
        qid = f'adm-test-q{next(seq)}-{secrets.token_hex(4)}'
        with db.pool().connection() as conn:
            conn.execute(
                'insert into qa_questions (id, question_title, question_body, asked_by, status) '
                "values (%s, 'Laptop untuk CS?', 'Bajet RM3000.', 'Ali', %s)", (qid, status))
        made['question'].append(qid)
        return qid

    def answer(question_id, status='approved'):
        aid = f'adm-test-a{next(seq)}-{secrets.token_hex(4)}'
        with db.pool().connection() as conn:
            conn.execute(
                'insert into qa_answers (id, question_id, body, answered_by, status) '
                "values (%s, %s, 'Ambil Swift 3.', 'Siti', %s)", (aid, question_id, status))
        made['answer'].append(aid)
        return aid

    def report(kind, post_id, n):
        with db.pool().connection() as conn:
            for i in range(n):
                conn.execute('insert into post_reports (kind, post_id, reporter) '
                             'values (%s, %s, %s)', (kind, post_id, f'{REPORTER}{i}'))

    yield type('Posts', (), {'submission': staticmethod(submission),
                             'question': staticmethod(question),
                             'answer': staticmethod(answer),
                             'report': staticmethod(report)})
    with db.pool().connection() as conn:
        for kind, ids in made.items():
            for pid in ids:
                conn.execute('delete from post_reports where kind = %s and post_id = %s',
                             (kind, pid))
        for table, kind in (('qa_answers', 'answer'), ('qa_questions', 'question'),
                            ('laptop_submissions', 'submission')):
            for pid in made[kind]:
                conn.execute(f'delete from {table} where id = %s', (pid,))


def signed_in(client, env):
    assert login(client, code=code_at(env)).status_code == 204
    return client


def listed(client, name):
    r = client.get('/admin-api/posts', params={'list': name})
    assert r.status_code == 200
    return r.json()


def status_of(table, pid):
    with db.pool().connection() as conn:
        return conn.execute(f'select status from {table} where id = %s',
                            (pid,)).fetchone()['status']


def test_lists_need_login(client, env, posts):
    sid = posts.submission()
    assert client.get('/admin-api/posts', params={'list': 'latest'}).status_code == 401
    assert client.get('/admin-api/log').status_code == 401
    assert client.post(f'/admin-api/posts/submission/{sid}/hide', headers=H).status_code == 401
    assert status_of('laptop_submissions', sid) == 'approved'


def test_reported_list_order(client, env, posts):
    one = posts.submission(created_at='2026-12-01T00:00:00Z')
    two = posts.submission(created_at='2026-11-01T00:00:00Z')  # older, but more reports
    unreported = posts.submission()
    posts.report('submission', one, 1)
    posts.report('submission', two, 2)
    signed_in(client, env)
    mine = [p for p in listed(client, 'reported') if p['id'] in (one, two, unreported)]
    assert [(p['id'], p['reports']) for p in mine] == [(two, 2), (one, 1)]
    assert mine[1] == {
        'kind': 'submission', 'id': one, 'author': 'Aina', 'title': 'Acer Swift 3',
        'text': 'Bagus.', 'questionTitle': None, 'status': 'approved', 'reports': 1,
        'createdAt': '2026-12-01T00:00:00Z', 'answers': 0, 'hasPhoto': False}


def test_list_shapes_for_question_and_answer(client, env, posts):
    qid = posts.question()
    aid = posts.answer(qid)
    signed_in(client, env)
    by_id = {p['id']: p for p in listed(client, 'latest')}
    q, a = by_id[qid], by_id[aid]
    assert (q['kind'], q['author'], q['title'], q['text'], q['questionTitle']) == (
        'question', 'Ali', 'Laptop untuk CS?', 'Bajet RM3000.', None)
    assert (a['kind'], a['author'], a['title'], a['text'], a['questionTitle']) == (
        'answer', 'Siti', None, 'Ambil Swift 3.', 'Laptop untuk CS?')
    assert q['reports'] == 0 and q['createdAt'].endswith('Z')


def test_hide_removes_from_public_and_unhide_restores(client, env, posts):
    sid = posts.submission()
    posts.report('submission', sid, 2)
    signed_in(client, env)
    public = lambda: {s['id'] for s in client.get('/api/submissions').json()}  # noqa: E731
    assert sid in public()

    r = client.post(f'/admin-api/posts/submission/{sid}/hide', headers=H)
    assert r.status_code == 200 and r.json() == {'status': 'rejected'}
    assert sid not in public()
    hidden = [p for p in listed(client, 'hidden') if p['id'] == sid]
    assert len(hidden) == 1 and hidden[0]['status'] == 'rejected'
    assert sid not in {p['id'] for p in listed(client, 'reported')}

    r = client.post(f'/admin-api/posts/submission/{sid}/unhide', headers=H)
    assert r.status_code == 200 and r.json() == {'status': 'approved'}
    assert sid in public()
    assert sid not in {p['id'] for p in listed(client, 'hidden')}
    with db.pool().connection() as conn:
        n = conn.execute("select count(*) as n from post_reports where kind = 'submission' "
                         'and post_id = %s', (sid,)).fetchone()['n']
    assert n == 0


def test_pending_post_is_in_hidden_list(client, env, posts):
    sid = posts.submission(status='pending')
    signed_in(client, env)
    assert sid in {p['id'] for p in listed(client, 'hidden')}


def test_hidden_question_keeps_answers(client, env, posts):
    # Review Focus 3: no cascade to the question's answers.
    qid = posts.question()
    aid = posts.answer(qid)
    signed_in(client, env)
    assert client.post(f'/admin-api/posts/question/{qid}/hide', headers=H).status_code == 200
    assert status_of('qa_questions', qid) == 'rejected'
    assert status_of('qa_answers', aid) == 'approved'
    assert qid in {p['id'] for p in listed(client, 'hidden')}


def test_unknown_post_404(client, env, posts):
    sid = posts.submission()
    signed_in(client, env)
    for path in ('/admin-api/posts/review/' + sid + '/hide',
                 '/admin-api/posts/submission/adm-test-missing/hide',
                 '/admin-api/posts/question/' + sid + '/unhide',  # right id, wrong kind
                 '/admin-api/posts/submission/' + 'x' * 65 + '/hide'):
        assert client.post(path, headers=H).status_code == 404, path
    assert status_of('laptop_submissions', sid) == 'approved'
    rows = admin_store.recent_log()
    assert [(r['action'], r['ok']) for r in rows[:4]] == [
        ('hide', False), ('unhide', False), ('hide', False), ('hide', False)]


def test_bad_list_422(client, env):
    signed_in(client, env)
    assert client.get('/admin-api/posts', params={'list': 'all'}).status_code == 422
    assert client.get('/admin-api/posts').status_code == 422


def test_seed_rows_never_listed_or_changed(client, env):
    seeds = {'submission': ('laptop_submissions', 'seed-s1'),
             'question': ('qa_questions', 'seed-q1'),
             'answer': ('qa_answers', 'seed-a1')}
    signed_in(client, env)
    for name in ('reported', 'hidden', 'latest'):
        ids = {p['id'] for p in listed(client, name)}
        assert not ids & {'seed-s1', 'seed-q1', 'seed-a1'}
    for kind, (table, pid) in seeds.items():
        before = status_of(table, pid)
        for action in ('hide', 'unhide'):
            r = client.post(f'/admin-api/posts/{kind}/{pid}/{action}', headers=H)
            assert r.status_code == 404
        assert status_of(table, pid) == before


def remove(client, kind, pid, headers=H):
    return client.post(f'/admin-api/posts/{kind}/{pid}/delete', headers=headers)


def exists(table, pid):
    with db.pool().connection() as conn:
        return conn.execute(f'select 1 from {table} where id = %s', (pid,)).fetchone() is not None


def reports_on(*ids):
    with db.pool().connection() as conn:
        return conn.execute('select count(*) as n from post_reports where post_id = any(%s)',
                            (list(ids),)).fetchone()['n']


@pytest.mark.parametrize('kind,status', [
    ('submission', 'rejected'), ('submission', 'pending'), ('answer', 'rejected')])
def test_delete_hidden_post(client, env, posts, kind, status):
    parent = posts.question() if kind == 'answer' else None
    pid = posts.answer(parent, status) if parent else posts.submission(status=status)
    other = posts.submission(status='rejected')
    posts.report(kind, pid, 3)
    posts.report('submission', other, 1)
    signed_in(client, env)
    r = remove(client, kind, pid)
    assert (r.status_code, r.json()) == (200, {'deleted': True, 'answers': 0})
    assert not exists(admin.TABLES[kind], pid) and reports_on(pid) == 0
    assert exists('laptop_submissions', other) and reports_on(other) == 1
    assert parent is None or exists('qa_questions', parent)
    assert pid not in {p['id'] for name in ('hidden', 'latest') for p in listed(client, name)}
    assert remove(client, kind, pid).status_code == 404
    log = client.get('/admin-api/log').json()[:2]
    assert [(x['action'], x['ok'], x['kind'], x['postId'], x['detail']) for x in log] == [
        ('delete', False, kind, pid, 'not found'), ('delete', True, kind, pid, '')]


def test_delete_question_takes_its_answers(client, env, posts):
    qid, kept = posts.question(status='rejected'), posts.question()
    mine = [posts.answer(qid), posts.answer(qid, 'rejected'), posts.answer(qid)]
    with db.pool().connection() as conn:
        conn.execute('update qa_answers set is_seed = true where id = %s', (mine[2],))
    other = posts.answer(kept)
    posts.report('question', qid, 1)
    posts.report('answer', mine[0], 2)
    signed_in(client, env)
    row = next(p for p in listed(client, 'hidden') if p['id'] == qid)
    assert row['answers'] == 3
    r = remove(client, 'question', qid)
    assert (r.status_code, r.json()) == (200, {'deleted': True, 'answers': 3})
    assert not exists('qa_questions', qid) and not any(exists('qa_answers', a) for a in mine)
    assert reports_on(qid, *mine) == 0
    assert exists('qa_questions', kept) and exists('qa_answers', other)


def test_delete_needs_a_hidden_post(client, env, posts):
    sid = posts.submission()
    seed = posts.submission(status='rejected')
    with db.pool().connection() as conn:
        conn.execute('update laptop_submissions set is_seed = true where id = %s', (seed,))
    signed_in(client, env)
    assert remove(client, 'submission', sid).status_code == 409
    assert client.get('/admin-api/log').json()[0]['detail'] == 'still showing'
    assert remove(client, 'submission', seed).status_code == 404
    assert remove(client, 'review', sid).status_code == 404
    assert remove(client, 'question', sid).status_code == 404
    assert remove(client, 'submission', 'x' * 65).status_code == 404
    assert exists('laptop_submissions', sid) and exists('laptop_submissions', seed)


def test_delete_guards(client, env, posts):
    sid = posts.submission(status='rejected')
    assert remove(client, 'submission', sid).status_code == 401
    signed_in(client, env)
    for headers in ({}, {'X-Admin': '1', 'Origin': 'https://evil.example'},
                    {'Origin': 'https://siswaspecs.com'}):
        assert remove(client, 'submission', sid, headers).status_code == 403
    assert exists('laptop_submissions', sid)


def test_hide_without_header_403(client, env, posts):
    sid = posts.submission()
    signed_in(client, env)
    for headers in ({'Origin': H['Origin']}, {'X-Admin': '1'},
                    {'X-Admin': '1', 'Origin': 'https://evil.example'}):
        r = client.post(f'/admin-api/posts/submission/{sid}/hide', headers=headers)
        assert r.status_code == 403
    assert status_of('laptop_submissions', sid) == 'approved'


def test_log_route_lists_actions(client, env, posts):
    sid = posts.submission()
    signed_in(client, env)
    assert client.post(f'/admin-api/posts/submission/{sid}/hide', headers=H).status_code == 200
    assert client.post(f'/admin-api/posts/submission/{sid}/unhide', headers=H).status_code == 200
    r = client.get('/admin-api/log')
    assert r.status_code == 200
    rows = r.json()
    assert [(x['action'], x['ok'], x['kind'], x['postId']) for x in rows[:3]] == [
        ('unhide', True, 'submission', sid), ('hide', True, 'submission', sid),
        ('login', True, None, None)]
    assert set(rows[0]) == {'at', 'action', 'ok', 'kind', 'postId', 'detail'}
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', rows[0]['at'])


def test_admin_responses_are_no_store(client, env, monkeypatch):
    def no_store(r):
        return r.headers.get('cache-control') == 'no-store'

    assert no_store(client.get('/admin-api/session'))  # 401
    r = login(client, code=code_at(env))
    assert r.status_code == 204 and no_store(r)
    r = client.get('/admin-api/posts', params={'list': 'latest'})
    assert r.status_code == 200 and no_store(r)
    r = client.get('/admin-api/posts', params={'list': 'nope'})
    assert r.status_code == 422 and no_store(r)
    r = client.post('/admin-api/posts/submission/x/hide')  # no CSRF header
    assert r.status_code == 403 and no_store(r)
    assert no_store(client.get('/admin-api/no-such-route'))  # 404
    assert 'no-store' not in client.get('/api/submissions').headers.get('cache-control', '')
    monkeypatch.delenv('ADMIN_TOTP_SECRET')
    r = client.get('/admin-api/session')
    assert r.status_code == 503 and no_store(r)
