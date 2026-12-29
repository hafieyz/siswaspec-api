"""The SSM certificate of a partner shop. Design: the site repo,
docs/specs/ssm-certificate.md.

  * The shop uploads a picture; the owner looks at it and verifies or rejects
    it. Either way the file is deleted. What stays is the date we checked and
    the expiry date.
  * look() gives the state. The shop's page, the admin, publishing and the
    owner's notices all use it.
  * A live card never goes off by itself, whatever the state.
  * A file is replaced, dropped or decided on while the partner's row is
    locked, so the owner can't verify a file the shop has just replaced.
"""
import logging
import secrets
from datetime import date, timedelta

import db
import photo_image
import photo_store
import rakan_notices as notices
import rakan_partners as partners
import rakan_rules as rules

log = logging.getLogger('siswaspec')

SOON_DAYS = 30     # remind the shop and the owner this long before the expiry date
AGAIN_MONTHS = 12  # a certificate without an expiry date is asked for again
WAIT_DAYS = 14     # "Give 14 days"
KEEP_DAYS = 30     # a file nobody checked


class Replaced(Exception): pass        # the shop has sent another file since
class NotExpired(Exception): pass
class AddressToCheck(Exception): pass  # without premises, only the certificate shows it


def key(cert_id: str) -> str:
    return f'certificates/{cert_id}.webp'


# ---------------------------------------------------------------- the state ---
def known(row: dict) -> bool:
    """False until the migration has run: then nothing is asked of anyone."""
    return 'cert_checked_on' in row


def due(row: dict, day: date) -> str:
    """What the last check says today, whatever has been sent since."""
    checked, expires = row['cert_checked_on'], row['cert_expires_on']
    if checked is None:
        return 'none'
    if expires and expires <= day:
        return 'expired'
    if row['cert_asked_on'] or (not expires and day >= rules.add_months(checked, AGAIN_MONTHS)):
        return 'asked'
    return 'soon' if expires and expires - timedelta(days=SOON_DAYS) <= day else 'valid'


def look(row: dict, waiting: dict | None, day: date) -> dict | None:
    """The part both the shop and the owner see."""
    if not known(row):
        return None
    now = due(row, day)
    return {'state': 'waiting' if waiting else 'rejected' if row['cert_reason'] else now,
            'due': now, 'reason': row['cert_reason'],
            'checkedOn': row['cert_checked_on'], 'expiresOn': row['cert_expires_on']}


def ok(row: dict, day: date) -> bool:
    """May a card that is not live be published?"""
    return not known(row) or due(row, day) not in ('none', 'expired')


def to_send(row: dict, waiting: dict | None, day: date) -> bool:
    """Must a shop that is not live send one before it sends its page?"""
    return known(row) and not waiting and due(row, day) in ('none', 'expired', 'asked')


def late(row: dict, waiting: dict | None, day: date) -> bool:
    """A live card whose certificate has expired waits for the owner's decision."""
    return (known(row) and not waiting and rules.is_live(row, day) and due(row, day) == 'expired'
            and (row['cert_wait_until'] is None or row['cert_wait_until'] <= day))


def remind_again_on(row: dict) -> date:
    """When the owner hears once more that nothing new was sent."""
    return row['cert_wait_until'] or row['cert_expires_on'] + timedelta(days=WAIT_DAYS)


def waiting_of(conn, rows: list[dict]) -> dict[str, dict]:
    """The file that waits, by partner."""
    if not rows or not known(rows[0]):
        return {}
    return {r['partner_id']: r for r in conn.execute(
        'select * from partner_certificates where not gone and partner_id = any(%s)',
        ([r['id'] for r in rows],)).fetchall()}


# ----------------------------------------------------------------- the shop ---
def add(pid: str, data: bytes, check) -> None:
    """Clean and store the picture, in place of one that still waits."""
    picture = photo_image.clean_page(data)
    cert_id = secrets.token_hex(16)
    saved = False
    try:
        photo_store.put(key(cert_id), picture)
        with db.pool().connection() as conn:
            check(partners.get(conn, pid))
            _drop(conn, pid)
            conn.execute('insert into partner_certificates (id, partner_id) values (%s, %s)',
                         (cert_id, pid))
            partners.set_(conn, pid, cert_reason=None)
        saved = True
    finally:
        if not saved:
            try:
                photo_store.delete([key(cert_id)])
            except photo_store.StoreDown:
                log.warning('rakan: unused file left in the bucket: %s', key(cert_id))
    delete_gone(pid)


# ---------------------------------------------------------------- the owner ---
def link(pid: str) -> dict:
    """The file that waits, with a link that ends after 10 minutes."""
    with db.pool().connection() as conn:
        c = conn.execute('select id from partner_certificates where partner_id = %s and not gone',
                         (pid,)).fetchone()
    if c is None:
        raise partners.NotFound
    if not photo_store.enabled():
        raise photo_store.StoreDown('photos are off')
    return {'id': c['id'], 'url': photo_store.signed_url(key(c['id']))}


def _drop(conn, pid: str) -> str | None:
    """No one can open the waiting file any more. Its id, or None."""
    c = conn.execute('update partner_certificates set gone = true where partner_id = %s and not gone '
                     'returning id', (pid,)).fetchone()
    return c and c['id']


def drop(conn, row: dict) -> None:
    if known(row):
        _drop(conn, row['id'])


def _decide(conn, pid: str, cert_id: str) -> dict:
    row = partners.get(conn, pid)
    had = _drop(conn, pid)
    if had is None:
        raise partners.NotFound
    if had != cert_id:
        raise Replaced  # rolls back: the new file still waits
    return row


def checked(row: dict, expires_on: date | None, address_checked: bool) -> dict:
    """The columns of a certificate the owner has just looked at."""
    if row['reach'] and not address_checked:
        raise AddressToCheck
    day = rules.today()
    return {'cert_checked_on': day, 'cert_expires_on': expires_on, 'cert_asked_on': None,
            'cert_wait_until': None, 'cert_reason': None,
            **({'address_checked_on': day} if row['reach'] else {})}


FORGET = {'cert_checked_on': None, 'cert_expires_on': None, 'cert_asked_on': None,
          'cert_wait_until': None, 'cert_reason': None}


def _accepted(conn, pid: str, expires_on: date | None) -> None:
    notices.add(conn, pid, 'cert', on=expires_on and str(expires_on))


def verify(pid: str, cert_id: str, expires_on: date | None, address_checked: bool) -> None:
    with db.pool().connection() as conn:
        row = _decide(conn, pid, cert_id)
        partners.set_(conn, pid, **checked(row, expires_on, address_checked))
        _accepted(conn, pid, expires_on)
    delete_gone(pid)


def reject(pid: str, cert_id: str, reason: str) -> None:
    with db.pool().connection() as conn:
        _decide(conn, pid, cert_id)
        partners.set_(conn, pid, cert_reason=reason)
        notices.add(conn, pid, 'certNo', reason=reason)
    delete_gone(pid)


def seen(pid: str, expires_on: date | None, address_checked: bool) -> None:
    """Shown to the owner in person or on WhatsApp: no file of ours."""
    with db.pool().connection() as conn:
        row = partners.get(conn, pid)
        partners.set_(conn, pid, **checked(row, expires_on, address_checked))
        _drop(conn, pid)
        _accepted(conn, pid, expires_on)
    delete_gone(pid)


def ask(pid: str) -> None:
    with db.pool().connection() as conn:
        partners.get(conn, pid)
        partners.set_(conn, pid, cert_asked_on=rules.today(), cert_reason=None)
        notices.add(conn, pid, 'certAsk')


def wait(pid: str) -> date:
    """More time for a shop whose certificate has expired."""
    until = rules.today() + timedelta(days=WAIT_DAYS)
    with db.pool().connection() as conn:
        row = partners.get(conn, pid)
        if known(row) and due(row, rules.today()) != 'expired':
            raise NotExpired
        partners.set_(conn, pid, cert_wait_until=until)
    return until


# ------------------------------------------------------------ daily tidy-up ---
def drop_old(conn, day: date) -> None:
    """Files nobody checked in time. The shop is asked to send one again."""
    told = conn.execute(
        'with old as (update partner_certificates set gone = true where not gone and '
        "(created_at at time zone 'Asia/Kuala_Lumpur')::date <= %s - %s returning partner_id) "
        "update partners set cert_reason = 'unchecked' where id in (select partner_id from old) "
        'returning id', (day, KEEP_DAYS)).fetchall()
    for r in told:
        notices.add(conn, r['id'], 'certNo', reason='unchecked')


def delete_gone(pid: str | None = None) -> bool:
    return partners.delete_files('partner_certificates', lambda i: [key(i)], pid)
