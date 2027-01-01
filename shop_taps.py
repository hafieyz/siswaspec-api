"""Taps on the nearby shops' buttons, as one total per shop, button and day.

Nothing about the visitor reaches the database. To keep totals honest, one
address counts at most PER_ADDRESS times per shop, button and day. It is not 1
because a whole campus can share an address. That tally is held in memory, keyed
by a hash, and starts again on a restart, like the helpful votes in main.py.
"""
import hashlib
import threading
from datetime import date, datetime, timedelta, timezone

import db

MYT = timezone(timedelta(hours=8))  # Malaysia has no daylight saving
PER_ADDRESS = 10
SEEN_MAX = 50_000
# The API does not know the shop list, so made-up ids are held back here:
# 84 shops with two buttons need 168 rows on the busiest possible day.
MAX_ROWS_A_DAY = 500

_seen: dict[str, int] = {}
_lock = threading.Lock()


def _today() -> date:
    return datetime.now(MYT).date()


def _take(key: str) -> bool:
    with _lock:
        if _seen.get(key, 0) >= PER_ADDRESS:
            return False
        if len(_seen) >= SEEN_MAX:
            _seen.clear()
        _seen[key] = _seen.get(key, 0) + 1
        return True


def _give_back(key: str) -> None:
    with _lock:
        left = _seen.get(key, 0) - 1
        if left > 0:
            _seen[key] = left
        else:
            _seen.pop(key, None)


def up_to_cap(what: str, ip: str, count) -> bool:
    """Run count() unless this address did so PER_ADDRESS times for `what`, which
    names the day too. One that counted nothing does not use up a turn."""
    key = hashlib.sha256(f'{what}|{ip}'.encode()).hexdigest()[:24]
    if not _take(key):
        return False
    counted = False
    try:
        counted = count()
    finally:
        if not counted:
            _give_back(key)
    return counted


def record(shop_id: str, kind: str, ip: str) -> bool:
    """Count one tap. False when it was left out by a cap."""
    day = _today()

    def count() -> bool:
        with db.pool().connection() as conn:
            return conn.execute(
                'update shop_taps set count = count + 1 '
                'where day = %s and shop_id = %s and kind = %s',
                (day, shop_id, kind)).rowcount == 1 or conn.execute(
                'insert into shop_taps (day, shop_id, kind, count) '
                'select %(day)s, %(shop)s, %(kind)s, 1 '
                'where (select count(*) from shop_taps where day = %(day)s) < %(most)s '
                'on conflict (day, shop_id, kind) do update set count = shop_taps.count + 1',
                {'day': day, 'shop': shop_id, 'kind': kind, 'most': MAX_ROWS_A_DAY}).rowcount == 1
    return up_to_cap(f'{day}|{shop_id}|{kind}', ip, count)
