"""The data behind GET /admin-api/overview: DeepSeek balance, Tanya activity,
shop taps (online and nearby shops) and moderation counts.

The advisor's tables (advisor_balance, advisor_spend, advisor_counters) are
created by the advisor repo's migrations and read here over the owner
connection. Until those migrations have run, the advisor and clicks panels are
null and the rest still answers. Each panel is its own query inside its own
savepoint, so one failing panel cannot spoil another. Logs carry only the
panel name and the error type.

"Today" is the Malaysian calendar day; "7 days" is today plus the 6 before it.
Nothing here identifies a visitor.
"""
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone

import psycopg

import rakan_partners

log = logging.getLogger('admin_overview')

MYT = timezone(timedelta(hours=8))  # Malaysia has no daylight saving
STALE_AFTER = timedelta(hours=2)
# (very_low below, low below) per currency; any other currency never goes low.
THRESHOLDS = {'USD': (0.50, 2.0), 'CNY': (3.50, 14.0)}
MIN_SPEND_DAYS = 3

CLICK_EVENT = re.compile(r'(card|listing|quickmatch|pick)_(shopee|lazada)_click')
PLACES = {'card': 'tanya', 'listing': 'browse', 'pick': 'picks', 'quickmatch': 'quickmatch'}


def balance_state(latest_good: dict | None, generated_at: datetime) -> str:
    """ok | low | very_low | failing | down. First matching rule wins."""
    if latest_good is not None and latest_good['available'] is False:
        return 'down'
    if latest_good is None or generated_at - latest_good['checked_at'] > STALE_AFTER:
        return 'failing'
    limits = THRESHOLDS.get(latest_good['currency'])
    amount = latest_good['amount']
    if limits is not None and amount is not None:
        if amount < limits[0]:
            return 'very_low'
        if amount < limits[1]:
            return 'low'
    return 'ok'


def days_left(amount: float | None, currency: str | None, past_spend: list[float]) -> int | None:
    """How many days the balance lasts at the recent average spend, or None."""
    if amount is None or currency != 'USD' or len(past_spend) < MIN_SPEND_DAYS:
        return None
    average = sum(past_spend) / len(past_spend)
    if average <= 0:
        return None
    return math.floor(amount / average)


def _f(x) -> float | None:
    return None if x is None else float(x)


def _iso(d: datetime | None) -> str | None:
    return None if d is None else d.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _panel(conn, name: str, build, *args):
    try:
        with conn.transaction():  # savepoint: a failed query leaves the rest usable
            return build(conn, *args)
    except psycopg.Error as e:
        log.warning('overview panel %s failed: %s', name, type(e).__name__)
        return None


def _counters(conn, names: tuple, first: date, today: date):
    return conn.execute(
        'select day, name, key, count from advisor_counters '
        'where name = any(%s) and day between %s and %s', (list(names), first, today)).fetchall()


def _advisor(conn, now: datetime, first: date, today: date) -> dict:
    newest = conn.execute('select daily_cap_usd from advisor_balance '
                          'order by checked_at desc limit 1').fetchone()
    checked = conn.execute('select checked_at from advisor_balance '
                           'order by checked_at desc limit 1').fetchone()
    good = conn.execute('select checked_at, available, amount, currency from advisor_balance '
                        'where ok order by checked_at desc limit 1').fetchone()
    spend_rows = {r['day']: float(r['usd']) for r in conn.execute(
        'select day, usd from advisor_spend where day between %s and %s',
        (first, today)).fetchall()}
    rows = _counters(conn, ('chat_started', 'recommended', 'limit_hit', 'category'), first, today)

    def totals(name):
        mine = [r for r in rows if r['name'] == name]
        return {'today': sum(r['count'] for r in mine if r['day'] == today),
                'last7': sum(r['count'] for r in mine)}

    by_course: dict[str, int] = {}
    for r in rows:
        if r['name'] == 'category':
            by_course[r['key']] = by_course.get(r['key'], 0) + r['count']
    top_courses = [k for k, _ in sorted(by_course.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]

    days = [first + timedelta(days=i) for i in range(7)]
    balance = None
    left = None
    if checked is not None:
        amount = _f(good['amount']) if good else None
        currency = good['currency'] if good else None
        balance = {
            'amount': amount, 'currency': currency,
            'available': good['available'] if good else None,
            'checkedAt': _iso(checked['checked_at']),
            'lastGoodAt': _iso(good['checked_at']) if good else None,
            'state': balance_state(good, now),
        }
        left = days_left(amount, currency, [spend_rows[d] for d in days[:-1] if d in spend_rows])
    return {
        'balance': balance,
        'daysLeft': left,
        'spend': {'today': spend_rows.get(today, 0.0), 'last7': sum(spend_rows.values()),
                  'cap': _f(newest['daily_cap_usd']) if newest else None,
                  'daily': [{'day': d.isoformat(), 'usd': spend_rows.get(d, 0.0)} for d in days]},
        'chats': totals('chat_started'),
        'recommended': totals('recommended'),
        'limitHits': totals('limit_hit'),
        'topCourses': top_courses,
    }


def _clicks(conn, now: datetime, first: date, today: date) -> dict:
    rows = _counters(conn, ('event', 'shop_click'), first, today)
    out = {'today': 0, 'last7': 0, 'byShop': {'shopee': 0, 'lazada': 0},
           'byPlace': {'tanya': 0, 'browse': 0, 'picks': 0, 'quickmatch': 0}}
    laptops: dict[tuple[str, str], int] = {}
    for r in rows:
        if r['name'] == 'event':
            event = r['key'].split('@')[0]  # drop the @phone / @desktop suffix
            m = CLICK_EVENT.fullmatch(event)  # only the 7 shop-tap events
            if not m:
                continue
            out['last7'] += r['count']
            if r['day'] == today:
                out['today'] += r['count']
            out['byShop'][m.group(2)] += r['count']
            out['byPlace'][PLACES[m.group(1)]] += r['count']
        else:
            parts = r['key'].split(':', 2)  # <place>:<shop>:<laptop>
            if len(parts) == 3:
                k = (parts[2], parts[1])
                laptops[k] = laptops.get(k, 0) + r['count']
    top = sorted(laptops.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    out['topLaptops'] = [{'id': lap, 'shop': shop, 'count': n} for (lap, shop), n in top]
    return out


def _shop_taps(conn, now: datetime, first: date, today: date) -> dict:
    # The buttons every nearby shop has. Partner shops' other buttons (step 2)
    # are left out so the figure means one thing.
    shops: dict[str, dict] = {}
    last7 = last30 = 0
    for r in conn.execute(
            'select shop_id, kind, sum(count)::int as n, '
            'coalesce(sum(count) filter (where day >= %s), 0)::int as recent from shop_taps '
            "where kind in ('directions', 'phone') and day between %s and %s "
            'group by shop_id, kind', (first, today - timedelta(days=29), today)).fetchall():
        shop = shops.setdefault(r['shop_id'], {'directions': 0, 'phone': 0})
        shop[r['kind']] = r['n']
        last30 += r['n']
        last7 += r['recent']
    top = sorted(shops.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))[:10]
    return {'last7': last7, 'last30': last30, 'topShops': [{'id': k, **v} for k, v in top]}


def _moderation(conn, now: datetime, first: date, today: date) -> dict:
    # Imported here: admin imports this module, and its _POSTS is the one
    # definition of what a post is (seed rows excluded).
    from admin import _POSTS
    row = conn.execute(
        "select count(*) filter (where status = 'approved' and reports >= 1)::int as reported, "
        "count(*) filter (where status in ('pending', 'rejected'))::int as hidden "
        f'from ({_POSTS}) p').fetchone()
    return {'reported': row['reported'], 'hidden': row['hidden']}


def _universities(conn, now: datetime, first: date, today: date) -> list[dict]:
    # Every university name students wrote, with its count: all statuses,
    # seed rows excluded. The admin page hides the names on the site's list,
    # so what is left is what the list is missing (docs/specs/university-list.md
    # in the site repo). Submissions only: questions have no university.
    rows = conn.execute(
        'select university as name, count(*)::int as count from laptop_submissions '
        'where not is_seed group by university order by 2 desc, 1').fetchall()
    return [{'name': r['name'], 'count': r['count']} for r in rows]


def _rakan(conn, now: datetime, first: date, today: date) -> dict:
    return rakan_partners.reminders(conn)


def overview(conn, now: datetime) -> dict:
    """Every panel for the Overview; a panel whose query fails is None."""
    today = now.astimezone(MYT).date()
    first = today - timedelta(days=6)
    return {
        'generatedAt': _iso(now),
        'advisor': _panel(conn, 'advisor', _advisor, now, first, today),
        'clicks': _panel(conn, 'clicks', _clicks, now, first, today),
        'shopTaps': _panel(conn, 'shopTaps', _shop_taps, now, first, today),
        'moderation': _panel(conn, 'moderation', _moderation, now, first, today),
        'universities': _panel(conn, 'universities', _universities, now, first, today),
        'rakan': _panel(conn, 'rakan', _rakan, now, first, today),
    }
