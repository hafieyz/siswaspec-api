"""What a shop asks the owner to do: a new password link, a change of address
or WhatsApp number, or going on after the end date.

One open request of each kind per shop; asking again changes nothing. A request
alone never changes anything: only the owner's answer does.
"""
import secrets
import threading

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

import db
import rakan_login as login
import rakan_partners as partners
import rakan_rules as rules

KEEP_DAYS = 90
FORGOT_A_DAY = 3  # password requests one number can make in a day

_forgot: dict[tuple, int] = {}  # (day, number) -> requests, in memory
_forgot_lock = threading.Lock()


class AlreadyOpen(Exception): pass


def add(pid: str, kind: str, value: str | None = None) -> None:
    with db.pool().connection() as conn:
        _add(conn, pid, kind, value)


def _add(conn, pid: str, kind: str, value: str | None) -> None:
    conn.execute('insert into partner_requests (id, partner_id, kind, value) '
                 "values (%s, %s, %s, %s) on conflict (partner_id, kind) where status = 'open' "
                 'do nothing', (secrets.token_hex(8), pid, kind, value))


def forgot(phone: str) -> None:
    """Never says whether the number is known."""
    with _forgot_lock:
        key = (rules.today(), phone)
        for old in [k for k in _forgot if k[0] != key[0]]:
            del _forgot[old]
        _forgot[key] = _forgot.get(key, 0) + 1
        if _forgot[key] > FORGOT_A_DAY:
            return
    with db.pool().connection() as conn:
        row = login.find(conn, phone)
        if row is not None:
            _add(conn, row['id'], 'password', None)


def open_kinds(conn, pid: str) -> list[str]:
    return [r['kind'] for r in conn.execute(
        "select kind from partner_requests where partner_id = %s and status = 'open' "
        'order by kind', (pid,)).fetchall()]


def for_owner() -> list[dict]:
    with db.pool().connection() as conn:
        return conn.execute(
            "select r.*, coalesce(p.live->>'name', p.draft->>'name') as shop_name, "
            'p.contact_phone, p.address, p.ends_on from partner_requests r '
            "join partners p on p.id = r.partner_id where r.status = 'open' "
            'order by r.created_at, r.id').fetchall()


def decide(rid: str, status: str) -> str:
    """Done, dismissed, or open again (undo). Done on a number changes it.
    Returns the partner's id."""
    with db.pool().connection() as conn:
        partners.one_at_a_time(conn)
        r = conn.execute('select * from partner_requests where id = %s for update',
                         (rid,)).fetchone()
        # Only a dismissal can be undone: a number has already been changed.
        if r is None or (r['status'] != 'open' if status != 'open' else r['status'] != 'dismissed'):
            raise partners.NotFound
        if status == 'done' and r['kind'] == 'number':
            _change_number(conn, r['partner_id'], r['value'])
        try:
            conn.execute('update partner_requests set status = %(s)s, decided_at = '
                         "case when %(s)s = 'open' then null else now() end where id = %(id)s",
                         {'s': status, 'id': rid})
        except UniqueViolation:
            raise AlreadyOpen
    return r['partner_id']


def _change_number(conn, pid: str, phone: str) -> None:
    """The login number, and the card's when it was the same one."""
    row = partners.get(conn, pid)
    values = {'contact_phone': phone}
    for version in ('draft', 'live'):
        if row[version] and row[version]['whatsapp'] == row['contact_phone']:
            values[version] = Jsonb({**row[version], 'whatsapp': phone})
            values['rev'] = row['rev'] + 1
    partners.changed_number(conn, partners.set_(conn, pid, **values))


def delete_old(conn, day) -> None:
    conn.execute("delete from partner_requests where status <> 'open' "
                 "and (decided_at at time zone 'Asia/Kuala_Lumpur')::date < %s - %s",
                 (day, KEEP_DAYS))
