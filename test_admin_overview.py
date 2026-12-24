"""Tests for GET /admin-api/overview. Run through dev/test-local.sh, never
against production. Needs the advisor tables from dev/advisor-tables.sql."""
import contextlib
from datetime import datetime, timezone
from decimal import Decimal

import psycopg
import pytest
from psycopg.rows import dict_row

import admin_overview
import db
from admin_overview import balance_state, days_left
# Fixtures and helpers shared with the other admin tests.
from test_admin import (  # noqa: F401
    clean, client, close_pool, env, password_hash, signed_in)

NOW = datetime(2026, 12, 14, 6, 5, tzinfo=timezone.utc)  # 14:05 MYT, 2026-12-14
GEN = NOW.timestamp()


def at(hh, mm=0, day=14):
    return datetime(2026, 12, day, hh, mm, tzinfo=timezone.utc)


def good(checked_at, available=True, amount=5.0, currency='USD'):
    return {'checked_at': checked_at, 'available': available, 'amount': amount,
            'currency': currency}


# ------------------------------------------------------- pure functions -----
def test_state_down_wins_over_stale():
    assert balance_state(good(at(1), available=False), NOW) == 'down'


def test_state_failing():
    assert balance_state(None, NOW) == 'failing'
    assert balance_state(good(at(4, 4)), NOW) == 'failing'  # 2 h 1 m old
    assert balance_state(good(at(4, 5)), NOW) == 'ok'       # exactly 2 h


@pytest.mark.parametrize('amount, currency, state', [
    (0.49, 'USD', 'very_low'), (0.50, 'USD', 'low'), (1.99, 'USD', 'low'),
    (2.00, 'USD', 'ok'), (3.49, 'CNY', 'very_low'), (3.50, 'CNY', 'low'),
    (13.99, 'CNY', 'low'), (14.0, 'CNY', 'ok'), (0.01, 'EUR', 'ok'),
])
def test_state_thresholds(amount, currency, state):
    assert balance_state(good(at(6), amount=amount, currency=currency), NOW) == state


def test_days_left():
    assert days_left(4.82, 'USD', [0.2, 0.3, 0.25]) == 19
    assert days_left(4.82, 'USD', [0.2, 0.3]) is None
    assert days_left(4.82, 'USD', [0, 0, 0]) is None
    assert days_left(4.82, 'CNY', [0.2, 0.3, 0.25]) is None
    assert days_left(None, 'USD', [0.2, 0.3, 0.25]) is None
    assert days_left(4.82, None, [0.2, 0.3, 0.25]) is None


# ---------------------------------------------------------------- routes -----
TABLES = ('advisor_counters', 'advisor_spend', 'advisor_balance')


@pytest.fixture(autouse=True)
def advisor_clean():
    def wipe():
        with db.pool().connection() as conn:
            conn.execute('truncate ' + ', '.join(TABLES))
            conn.execute("delete from laptop_submissions where id like 'ovw-test-%'")
    wipe()
    yield
    wipe()


@pytest.fixture
def fixed_clock(env):
    env['clock']['t'] = GEN  # set BEFORE signing in so the session is valid
    return env


def fetch(client, env, sign_in=True):
    if sign_in:
        signed_in(client, env)
    r = client.get('/admin-api/overview')
    assert r.status_code == 200
    return r


def counters(rows):
    with db.pool().connection() as conn:
        for day, name, key, n in rows:
            conn.execute('insert into advisor_counters (day, name, key, count) '
                         'values (%s, %s, %s, %s)', (f'2026-12-{day:02d}', name, key, n))


def balance(rows):
    with db.pool().connection() as conn:
        for checked_at, ok, available, amount, currency, cap in rows:
            conn.execute('insert into advisor_balance values (%s, %s, %s, %s, %s, %s)',
                         (checked_at, ok, available, amount, currency, cap))


def spend(rows):
    with db.pool().connection() as conn:
        for day, usd in rows:
            conn.execute('insert into advisor_spend values (%s, %s)', (f'2026-12-{day:02d}', usd))


def test_overview_requires_admin(client, env):
    assert client.get('/admin-api/overview').status_code == 401


def test_overview_no_store(client, fixed_clock):
    assert fetch(client, fixed_clock).headers['cache-control'] == 'no-store'


def walk(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from walk(v)
    else:
        yield x


def seed_everything():
    balance([(at(3), True, True, 4.0, 'USD', 2.0), (at(6), True, True, 4.82, 'USD', 3.0)])
    spend([(14, 0.9), (13, 0.2), (12, 0.3), (11, 0.25), (9, 0.3), (1, 9)])
    counters([
        (14, 'chat_started', 'phone', 3), (14, 'chat_started', 'desktop', 2),
        (14, 'chat_started', '', 1), (10, 'chat_started', 'phone', 4),
        (1, 'chat_started', 'phone', 5),
        (14, 'recommended', 'lap1', 2), (13, 'recommended', 'lap2', 3),
        (14, 'limit_hit', 'capped', 1), (12, 'limit_hit', 'ip', 2),
        (14, 'category', 'cs', 5), (10, 'category', 'cs', 2), (13, 'category', 'law', 4),
        (13, 'category', 'med', 3), (13, 'category', 'art', 1), (1, 'category', 'bio', 99),
        (14, 'event', 'card_shopee_click@phone', 3), (14, 'event', 'card_shopee_click@desktop', 1),
        (14, 'event', 'card_lazada_click', 2), (14, 'event', 'hero_prompt', 50),
        (13, 'event', 'listing_shopee_click@phone', 4), (13, 'event', 'pick_shopee_click', 5),
        (13, 'event', 'quickmatch_lazada_click@desktop', 6),
        (14, 'event', 'followup_chip_click', 7), (13, 'event', 'hero_review_click@phone', 8),
        (1, 'event', 'card_shopee_click', 100),
        (14, 'shop_click', 'tanya:shopee:lap1', 3), (13, 'shop_click', 'browse:shopee:lap1', 2),
        (13, 'shop_click', 'tanya:lazada:lap1', 1), (13, 'shop_click', 'picks:shopee:lap2', 4),
        (13, 'shop_click', 'tanya:shopee:lap3', 1), (13, 'shop_click', 'tanya:shopee:lap4', 1),
        (13, 'shop_click', 'tanya:shopee:lap5', 1), (1, 'shop_click', 'tanya:shopee:lap9', 50),
    ])


def test_overview_shape_and_numbers(client, fixed_clock):
    seed_everything()
    data = fetch(client, fixed_clock).json()
    assert data['generatedAt'] == '2026-12-14T06:05:00Z'
    a = data['advisor']
    assert a['balance'] == {'amount': 4.82, 'currency': 'USD', 'available': True,
                            'checkedAt': '2026-12-14T06:00:00Z',
                            'lastGoodAt': '2026-12-14T06:00:00Z', 'state': 'ok'}
    assert a['daysLeft'] == 18  # past spend 0.3, 0.25, 0.3, 0.2: avg 0.2625
    assert a['spend']['cap'] == 3.0
    assert a['spend']['today'] == 0.9
    assert a['spend']['last7'] == pytest.approx(1.95)
    assert a['spend']['daily'] == [
        {'day': d, 'usd': u} for d, u in [
            ('2026-12-08', 0), ('2026-12-09', 0.3), ('2026-12-10', 0), ('2026-12-11', 0.25),
            ('2026-12-12', 0.3), ('2026-12-13', 0.2), ('2026-12-14', 0.9)]]
    assert a['chats'] == {'today': 6, 'last7': 10}
    assert a['recommended'] == {'today': 2, 'last7': 5}
    assert a['limitHits'] == {'today': 1, 'last7': 3}
    assert a['topCourses'] == ['cs', 'law', 'med']
    c = data['clicks']
    assert c['today'] == 6 and c['last7'] == 21
    assert c['byShop'] == {'shopee': 13, 'lazada': 8}
    assert c['last7'] == c['byShop']['shopee'] + c['byShop']['lazada']
    assert c['today'] == 6  # card taps of 2026-12-14 only; non-shop *_click rows excluded
    assert c['byPlace'] == {'tanya': 6, 'browse': 4, 'picks': 5, 'quickmatch': 6}
    assert c['topLaptops'] == [
        {'id': 'lap1', 'shop': 'shopee', 'count': 5}, {'id': 'lap2', 'shop': 'shopee', 'count': 4},
        {'id': 'lap1', 'shop': 'lazada', 'count': 1}, {'id': 'lap3', 'shop': 'shopee', 'count': 1},
        {'id': 'lap4', 'shop': 'shopee', 'count': 1}]
    assert set(data['moderation']) == {'reported', 'hidden'}


def test_numbers_are_plain_numbers(fixed_clock):
    seed_everything()
    with db.pool().connection() as conn:
        out = admin_overview.overview(conn, NOW)
    for v in walk(out):
        assert not isinstance(v, Decimal)
        assert v is None or isinstance(v, (str, bool, int, float))


def test_moderation_counts(client, fixed_clock):
    base = fetch(client, fixed_clock).json()['moderation']
    with db.pool().connection() as conn:
        conn.execute(
            'insert into laptop_submissions (id, name, university, course, course_category, '
            'laptop_brand, laptop_model, ram_gb, storage_gb, price_rm, rating, review_text, '
            "status) select 'ovw-test-h' || g, 'Aina', 'UM', 'CS', 'CS', 'Acer', 'Swift', 16, "
            "512, 3000, 4, 'Bagus.', case when g % 2 = 0 then 'pending' else 'rejected' end "
            'from generate_series(1, 201) g')
        conn.execute(
            'insert into laptop_submissions (id, name, university, course, course_category, '
            'laptop_brand, laptop_model, ram_gb, storage_gb, price_rm, rating, review_text, '
            "status) values ('ovw-test-r1', 'Aina', 'UM', 'CS', 'CS', 'Acer', 'Swift', 16, "
            "512, 3000, 4, 'Bagus.', 'approved'), ('ovw-test-r0', 'Aina', 'UM', 'CS', 'CS', "
            "'Acer', 'Swift', 16, 512, 3000, 4, 'Bagus.', 'approved')")
        conn.execute("insert into post_reports (kind, post_id, reporter) "
                     "values ('submission', 'ovw-test-r1', 'ovw-test-reporter')")
    try:
        now = fetch(client, fixed_clock, sign_in=False).json()['moderation']
        assert now['hidden'] == base['hidden'] + 201
        assert now['reported'] == base['reported'] + 1
    finally:
        with db.pool().connection() as conn:
            conn.execute("delete from post_reports where post_id = 'ovw-test-r1'")


def add_posts(rows):
    """rows: (id suffix, university, status, is_seed)."""
    with db.pool().connection() as conn:
        for sfx, uni, status, seed in rows:
            conn.execute(
                'insert into laptop_submissions (id, name, university, course, course_category, '
                'laptop_brand, laptop_model, ram_gb, storage_gb, price_rm, rating, review_text, '
                "status, is_seed) values (%s, 'Aina', %s, 'CS', 'CS', 'Acer', 'Swift', 16, 512, "
                "3000, 4, 'Bagus.', %s, %s)", ('ovw-test-u' + sfx, uni, status, seed))


def mine(panel):
    return [u for u in panel if u['name'].startswith('Ovw ')]


def test_universities_panel_counts_each_exact_name(client, fixed_clock):
    add_posts([('1', 'Ovw UPTM', 'approved', False), ('2', 'Ovw UPTM', 'approved', False),
               ('3', 'Ovw Universiti Malaya', 'approved', False),
               ('4', 'Ovw Universiti Malaya', 'approved', True)])
    unis = fetch(client, fixed_clock).json()['universities']
    assert mine(unis) == [{'name': 'Ovw UPTM', 'count': 2}, {'name': 'Ovw Universiti Malaya', 'count': 1}]


def test_universities_panel_counts_hidden_posts(client, fixed_clock):
    add_posts([('5', 'Ovw Kolej X', 'pending', False), ('6', 'Ovw Kolej X', 'rejected', False)])
    unis = fetch(client, fixed_clock).json()['universities']
    assert mine(unis) == [{'name': 'Ovw Kolej X', 'count': 2}]


def test_balance_fields(client, fixed_clock):
    balance([(at(3), True, True, 4.82, 'USD', 3.0), (at(6), False, None, None, None, 3.0)])
    b = fetch(client, fixed_clock).json()['advisor']['balance']
    assert b['checkedAt'] == '2026-12-14T06:00:00Z'
    assert b['lastGoodAt'] == '2026-12-14T03:00:00Z'
    assert b['state'] == 'failing'
    assert b['amount'] == 4.82


def test_no_balance_rows(client, fixed_clock):
    spend([(14, 0.5)])
    a = fetch(client, fixed_clock).json()['advisor']
    assert a['balance'] is None and a['daysLeft'] is None
    assert a['spend']['cap'] is None
    assert len(a['spend']['daily']) == 7


def test_only_failed_rows_is_failing(client, fixed_clock):
    balance([(at(6), False, None, None, None, 3.0)])
    b = fetch(client, fixed_clock).json()['advisor']['balance']
    assert b['state'] == 'failing'
    assert b['lastGoodAt'] is None and b['amount'] is None


def test_missing_advisor_tables(client, fixed_clock, monkeypatch):
    signed_in(client, fixed_clock)

    class NoAdvisorPool:
        """Hands out a connection on which the advisor tables were dropped
        inside a transaction that is rolled back, so nothing is lost."""
        @contextlib.contextmanager
        def connection(self):
            with psycopg.connect(db.dsn(), row_factory=dict_row) as conn:
                conn.execute('drop table ' + ', '.join(TABLES) + ', advisor_ip_usage')
                try:
                    yield conn
                finally:
                    conn.rollback()

    monkeypatch.setattr(db, 'pool', lambda: NoAdvisorPool())
    r = client.get('/admin-api/overview')
    assert r.status_code == 200
    data = r.json()
    assert data['advisor'] is None and data['clicks'] is None
    assert set(data['moderation']) == {'reported', 'hidden'}
    assert data['generatedAt'] == '2026-12-14T06:05:00Z'


# -------------------------------------------------------------- shop taps -----
@pytest.fixture
def taps():
    def wipe():
        with db.pool().connection() as conn:
            conn.execute('truncate shop_taps')
    wipe()
    yield
    wipe()


def test_shop_taps_totals_and_order(client, fixed_clock, taps):
    with db.pool().connection() as conn:
        for day, shop, kind, n in [
                ('2026-12-14', 'o-b', 'directions', 3), ('2026-12-08', 'o-b', 'phone', 2),
                ('2026-12-07', 'o-a', 'directions', 5), ('2026-11-15', 'o-c', 'phone', 1),
                ('2026-11-14', 'o-c', 'phone', 90),  # 31 days back: left out
                ('2026-12-14', 'o-a', 'open', 7)]:   # partner buttons: step 2
            conn.execute('insert into shop_taps values (%s, %s, %s, %s)', (day, shop, kind, n))
    assert fetch(client, fixed_clock).json()['shopTaps'] == {
        'last7': 5, 'last30': 11,
        'topShops': [{'id': 'o-a', 'directions': 5, 'phone': 0},
                     {'id': 'o-b', 'directions': 3, 'phone': 2},
                     {'id': 'o-c', 'directions': 0, 'phone': 1}]}


def test_shop_taps_missing_table_leaves_the_rest(client, fixed_clock, taps):
    with db.pool().connection() as conn:
        conn.execute('alter table shop_taps rename to shop_taps_away')
    try:
        data = fetch(client, fixed_clock).json()
    finally:
        with db.pool().connection() as conn:
            conn.execute('alter table shop_taps_away rename to shop_taps')
    assert data['shopTaps'] is None and data['moderation'] is not None
