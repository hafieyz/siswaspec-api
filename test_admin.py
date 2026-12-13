"""Tests for admin_store (database). Run through dev/test-local.sh, never
against production."""
import base64
import os
import secrets
import threading

# Same defaults as test_api.py, set BEFORE main or db is imported (the rate
# limit decorators read the env at import time).
os.environ.setdefault('SISWASPEC_WRITE_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_VOTE_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_READ_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_REPORT_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_ADMIN_LOGIN_LIMIT', '1000/minute')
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
