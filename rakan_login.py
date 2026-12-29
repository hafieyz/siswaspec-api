"""How a partner shop logs in: one-time link, password, session.

  * The owner makes a link and sends it. It works once, for 3 days, and a new
    one replaces it. The shop sets its password with it; that ends every open
    login. Until then the old password still works.
  * Nothing here shares anything with the owner's login.
  * Link codes and session tokens are random and kept only as hashes.
  * A wrong number and a wrong password take the same time and get the same
    answer, and a pause is per number typed, known or not, so the page can't be
    used to find out who is a partner. The count is held in memory for a single
    process (the Procfile runs one worker) and starts again on a restart.
"""
import hashlib
import secrets
import threading
import time
from datetime import datetime

import db
import rakan_partners as partners
from admin_auth import hash_password, verify_password

LINK_DAYS = 3
SESSION_DAYS = 30
MAX_FAILURES = 5
PAUSE_SECONDS = 900
TRIES_MAX = 20_000

now = time.time  # tests replace this
_lock = threading.Lock()  # one password at a time: scrypt needs 16 MB each
_tries: dict[str, tuple[int, float]] = {}  # number -> (wrong passwords, forget after)
_NOBODY = hash_password(secrets.token_hex(16))


class Wrong(Exception): pass
class Paused(Exception): pass
class DeadLink(Exception): pass
class NumberInUse(Exception): pass


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def find(conn, phone: str, with_password: bool = False) -> dict | None:
    """The shop a number stands for: a current one before an ended one."""
    return conn.execute(
        'select * from partners where contact_phone = %s and (password_hash is not null or not %s) '
        "order by status = 'ended', password_hash is null, created_at desc, id limit 1",
        (phone, with_password)).fetchone()


def check_number_free(conn, row: dict) -> None:
    """Two current shops can't log in with the same number."""
    if row['status'] != 'ended' and conn.execute(
            "select 1 from partners p where contact_phone = %s and id <> %s and status <> 'ended' "
            'and (password_hash is not null or exists (select 1 from partner_links l '
            'where l.partner_id = p.id and l.expires_at > now()))',
            (row['contact_phone'], row['id'])).fetchone():
        raise NumberInUse


# -------------------------------------------------------------------- links ---
def make_link(pid: str) -> tuple[str, datetime]:
    """A new one-time code. Any open password request is answered by it."""
    code = secrets.token_urlsafe(32)
    with db.pool().connection() as conn:
        partners.one_at_a_time(conn)
        check_number_free(conn, partners.get(conn, pid))
        until = conn.execute(
            'insert into partner_links (partner_id, code_hash, expires_at) '
            'values (%s, %s, now() + make_interval(days => %s)) '
            'on conflict (partner_id) do update set code_hash = excluded.code_hash, '
            'expires_at = excluded.expires_at returning expires_at',
            (pid, _hash(code), LINK_DAYS)).fetchone()['expires_at']
        conn.execute("update partner_requests set status = 'done', decided_at = now() "
                     "where partner_id = %s and kind = 'password' and status = 'open'", (pid,))
    return code, until


def link_shop(code: str) -> dict:
    """Whose link this is. Looking does not use it up."""
    with db.pool().connection() as conn:
        row = conn.execute('select p.* from partner_links l join partners p on p.id = l.partner_id '
                           'where l.code_hash = %s and l.expires_at > now()',
                           (_hash(code),)).fetchone()
    if row is None:
        raise DeadLink
    return row


def set_password(code: str, password: str) -> str:
    """Use the link up, set the password, end every login and start one."""
    link_shop(code)  # a dead link costs no scrypt
    with _lock:
        hashed = hash_password(password)
    with db.pool().connection() as conn:
        used = conn.execute('delete from partner_links where code_hash = %s and expires_at > now() '
                            'returning partner_id', (_hash(code),)).fetchone()
        if used is None:
            raise DeadLink
        row = conn.execute('update partners set password_hash = %s where id = %s returning *',
                           (hashed, used['partner_id'])).fetchone()
        end_all(conn, row['id'])
        token = _start(conn, row['id'])
    with _lock:
        _tries.pop(row['contact_phone'], None)
    return token


# ------------------------------------------------------------------- logins ---
def _start(conn, pid: str) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute('insert into partner_sessions (token_hash, partner_id, expires_at) '
                 'values (%s, %s, now() + make_interval(days => %s))',
                 (_hash(token), pid, SESSION_DAYS))
    return token


def _count_failure(phone: str, t: float) -> None:
    if len(_tries) >= TRIES_MAX:
        for old in [p for p, (_, until) in _tries.items() if until <= t]:
            del _tries[old]
        if len(_tries) >= TRIES_MAX:
            _tries.clear()
    wrong, until = _tries.get(phone, (0, 0))
    _tries[phone] = (wrong + 1 if until > t else 1, t + PAUSE_SECONDS)


def login(phone: str, password: str) -> str:
    with _lock:
        t = now()
        wrong, until = _tries.get(phone, (0, 0))
        if wrong >= MAX_FAILURES and until > t:
            raise Paused
        with db.pool().connection() as conn:
            row = find(conn, phone, with_password=True)
        right = verify_password(password, row['password_hash'] if row else _NOBODY)
        if row is None or not right:
            _count_failure(phone, t)
            raise Wrong
        _tries.pop(phone, None)
        with db.pool().connection() as conn:
            # The password may have been changed since it was read.
            if partners.get(conn, row['id'])['password_hash'] != row['password_hash']:
                raise Wrong
            return _start(conn, row['id'])


def shop_for(token: str) -> dict | None:
    with db.pool().connection() as conn:
        return conn.execute('select p.* from partner_sessions s join partners p on p.id = s.partner_id '
                            'where s.token_hash = %s and s.expires_at > now()',
                            (_hash(token),)).fetchone()


def logout(token: str) -> None:
    with db.pool().connection() as conn:
        conn.execute('delete from partner_sessions where token_hash = %s', (_hash(token),))


def logout_everywhere(pid: str) -> None:
    with db.pool().connection() as conn:
        partners.get(conn, pid)
        end_all(conn, pid)


def end_all(conn, pid: str) -> None:
    conn.execute('delete from partner_sessions where partner_id = %s', (pid,))


def delete_old(conn) -> None:
    conn.execute('delete from partner_links where expires_at < now()')
    conn.execute('delete from partner_sessions where expires_at < now()')
