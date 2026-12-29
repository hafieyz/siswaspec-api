"""Counting taps on nearby shops. Run through dev/test-local.sh, never against
production."""
import contextlib
from datetime import datetime
from pathlib import Path

import pytest

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import client, close_pool, env, password_hash  # noqa: F401
import db
import main
import shop_taps


@pytest.fixture(autouse=True)
def fresh():
    def wipe():
        shop_taps._seen.clear()
        main.limiter.reset()
        with db.pool().connection() as conn:
            conn.execute('truncate shop_taps')
    wipe()
    yield
    wipe()


@contextlib.contextmanager
def no_table():
    with db.pool().connection() as conn:
        conn.execute('alter table shop_taps rename to shop_taps_away')
    try:
        yield
    finally:
        with db.pool().connection() as conn:
            conn.execute('alter table shop_taps_away rename to shop_taps')


def rows():
    with db.pool().connection() as conn:
        return conn.execute('select * from shop_taps order by shop_id, kind').fetchall()


def tap(client, shop='o-n1', kind='directions', ip='203.0.113.1'):
    return client.post(f'/api/shops/{shop}/tap/{kind}', headers={'X-Forwarded-For': ip})


def test_taps_add_up_and_keep_nothing_else(client):
    assert tap(client).status_code == 204 and tap(client).status_code == 204
    assert tap(client, kind='phone').status_code == 204
    today = datetime.now(main.MYT).date()
    assert rows() == [{'day': today, 'shop_id': 'o-n1', 'kind': 'directions', 'count': 2},
                      {'day': today, 'shop_id': 'o-n1', 'kind': 'phone', 'count': 1}]


def test_one_address_is_capped_per_button(client):
    # A campus shares one address, so 10 count; more from it that day do not.
    for _ in range(12):
        assert tap(client).status_code == 204
    assert rows()[0]['count'] == 10
    tap(client, ip='203.0.113.2')
    tap(client, shop='o-n2')
    assert [(r['shop_id'], r['count']) for r in rows()] == [('o-n1', 11), ('o-n2', 1)]


def test_a_new_day_counts_again(client, monkeypatch):
    for _ in range(11):
        tap(client)
    monkeypatch.setattr(shop_taps, '_today', lambda: datetime(2030, 1, 2).date())
    tap(client)
    assert sorted(r['count'] for r in rows()) == [1, 10]


@pytest.mark.parametrize('path', ['X y/tap/phone', 'a/tap/phone', 'o-n1/tap/x',
                                  'o' * 61 + '/tap/phone'])
def test_wrong_shop_or_button_refused(client, path):
    assert client.post('/api/shops/' + path).status_code == 422
    assert rows() == []


def test_made_up_shops_cannot_fill_the_table(client, monkeypatch):
    monkeypatch.setattr(shop_taps, 'MAX_ROWS_A_DAY', 2)
    for shop in ('o-n1', 'o-n2', 'o-n3', 'o-n1'):
        assert tap(client, shop=shop).status_code == 204
    assert [(r['shop_id'], r['count']) for r in rows()] == [('o-n1', 2), ('o-n2', 1)]


def test_unavailable_until_the_migration_has_run(client):
    with no_table():
        assert tap(client).status_code == 503
    # The refused tap did not use up the visitor's allowance.
    assert shop_taps._seen == {}


def test_fast_taps_are_slowed(client):
    codes = [tap(client, shop=f'o-n{i}').status_code for i in range(31)]
    assert codes[:30] == [204] * 30 and codes[30] == 429
    assert tap(client, ip='203.0.113.9').status_code == 204


def test_links_are_not_counted_before_their_migration(client, monkeypatch):
    monkeypatch.setattr(main.rakan_partners, 'is_live_tap_id', lambda i: True)
    sql = Path('migrations/2026-12-30_shop_links.sql').read_text()
    with db.pool().connection() as conn:
        conn.execute('alter table shop_taps drop constraint shop_taps_kind_check, add constraint '
                     "shop_taps_kind_check check (kind in ('directions', 'phone', 'whatsapp', 'open', 'code'))")
    try:
        assert tap(client, kind='website').status_code == 503
        assert tap(client, kind='open').status_code == 204
    finally:
        with db.pool().connection() as conn:
            conn.execute(sql)
            conn.execute(sql)  # twice is safe
    assert tap(client, kind='website').status_code == tap(client, kind='social').status_code == 204
    assert tap(client, kind='shopee').status_code == 422
    assert [r['kind'] for r in rows()] == ['open', 'social', 'website']
