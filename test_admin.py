"""Tests for admin_store (database). Run through dev/test-local.sh, never
against production."""
import os
import threading

# Same defaults as test_api.py, set BEFORE main or db is imported (the rate
# limit decorators read the env at import time).
os.environ.setdefault('SISWASPEC_WRITE_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_VOTE_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_READ_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_REPORT_LIMIT', '1000/minute')
os.environ.setdefault('SISWASPEC_ALLOWED_ORIGINS',
                      'https://siswaspecs.com,https://siswaspec.netlify.app,'
                      'http://localhost:8904')

import pytest  # noqa: E402

import admin_store  # noqa: E402
import db  # noqa: E402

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
