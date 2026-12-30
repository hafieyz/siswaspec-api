"""What a shop may do to its own page.

  * At once: hours, phone for calls, closing dates, "prices still right". These
    go into draft and live together. A link taken out also leaves both.
  * After the owner's check: name, services and prices, photos, offer, and links
    that are new or different. They go into draft only; sending sets sent_at.
    The owner approves by publishing the draft they looked at
    (rakan_partners.publish), or rejects with a reason.
  * The SSM certificate: a file that waits for the owner's check
    (rakan_certificates). A shop that is not live yet sends one before it can
    send its page; it does not wait for the check.
  * Everything else is the owner's.

Every function takes the id of the logged-in shop, never one from a browser.
"""
from datetime import date, timedelta

from psycopg.types.json import Jsonb

import db
import rakan_certificates as certificates
import rakan_partners as partners
import rakan_requests as requests
import rakan_rules as rules

LONGEST_CLOSING = 120  # days ahead


class Ended(Exception): pass
class PricesWaiting(Exception): pass
class NothingNew(Exception): pass
class NotLive(Exception): pass


def can_edit(row: dict) -> bool:
    return partners.state(row) in ('draft', 'live')


def check_open(row: dict) -> dict:
    if not can_edit(row):
        raise Ended
    return row


def _open(conn, pid: str) -> dict:
    return check_open(partners.get(conn, pid))


def prices_waiting(row: dict) -> bool:
    return bool(row['sent_at'] and row['live']
                and row['draft']['services'] != row['live']['services'])


def missing(row: dict, draft: dict, waiting: dict | None) -> list[str]:
    """What a shop still has to fill in before it may send its page. A photo is
    asked of the shop, not of the owner; the student offer is optional."""
    out = rules.missing(rules.Content(**draft)) + ([] if draft['photos'] else ['photos'])
    if partners.state(row) != 'live' and certificates.to_send(row, waiting, rules.today()):
        out.append('certificate')
    return out


# ------------------------------------------------------------------ at once ---
def _both(conn, row: dict, **values) -> None:
    live = {'live': Jsonb({**row['live'], **values})} if row['live'] else {}
    partners.set_(conn, row['id'], draft=Jsonb({**row['draft'], **values}),
                  rev=row['rev'] + 1, **live)


def set_now(pid: str, **values) -> None:
    """hours or phone, already checked."""
    with db.pool().connection() as conn:
        _both(conn, _open(conn, pid), **values)


def prices_still_right(pid: str) -> None:
    with db.pool().connection() as conn:
        row = _open(conn, pid)
        if prices_waiting(row):
            raise PricesWaiting
        if not row['live'] or not row['live']['pricesOn']:
            raise NotLive
        _both(conn, row, pricesOn=rules.today().isoformat())


def shut_today(row: dict) -> dict:
    return {'closed_day': rules.today()}


def open_again(row: dict) -> dict:
    """"Buka semula": today's sign, and a closing that has already begun."""
    begun = row['closed_from'] and row['closed_from'] <= rules.today()
    return {'closed_day': None, **({'closed_from': None, 'closed_to': None} if begun else {})}


def shut_between(first: date | None, last: date | None):
    return lambda row: {'closed_from': first, 'closed_to': last}


def close(pid: str, change) -> None:
    """change: one of the three above. They serve a branch too (rakan_branches)."""
    with db.pool().connection() as conn:
        partners.set_(conn, pid, **change(_open(conn, pid)))


def closings(row: dict, day: date) -> dict:
    """A closing that is over is no longer shown."""
    ahead = bool(row['closed_to'] and row['closed_to'] >= day)
    return {'closedToday': row['closed_day'] == day,
            'closedFrom': row['closed_from'] if ahead else None,
            'closedTo': row['closed_to'] if ahead else None,
            'closedUntil': rules.closed_until(row, day)}


# ---------------------------------------------------------- after the check ---
def save(pid: str, rev: int, changes: dict, send: bool) -> int:
    """changes: some of name, services, photos, offer and links, as plain JSON."""
    with db.pool().connection() as conn:
        row = _open(conn, pid)
        if row['rev'] != rev:
            raise partners.Stale
        draft = rules.stored({**row['draft'], **changes})
        live = _without_emptied(row['live'], changes)
        partners.check_photos(conn, pid, draft['photos'])
        if draft['services'] != row['draft']['services']:
            draft['pricesOn'] = _prices_on(row, draft['services'])
        values = {}
        if send:
            left = missing(row, draft, certificates.waiting_of(conn, [row]).get(pid))
            if left:
                raise partners.NotReady(left)
            if draft == row['live']:
                raise NothingNew
            values = {'sent_at': rules.now(), 'reject_reason': None}
        if draft == live:  # what is left needs no check
            values = {'sent_at': None, 'reject_reason': None}
        if live != row['live']:
            values['live'] = Jsonb(live)
        row = partners.set_(conn, pid, draft=Jsonb(draft), rev=rev + 1, **values)
        partners.mark_gone(conn, row)
    partners.delete_gone(pid)
    return row['rev']


def _without_emptied(live: dict | None, changes: dict) -> dict | None:
    """The live card without the links that the shop just took out."""
    if not live or 'links' not in changes:
        return live
    left = {k: v for k, v in live.get('links', {}).items() if k in changes['links']}
    return rules.stored({**live, 'links': left})


def _prices_on(row: dict, services: list[dict]) -> str | None:
    if row['live'] and services == row['live']['services']:
        return row['live']['pricesOn']  # put back as it was
    return rules.today().isoformat() if any(s['priceRm'] is not None for s in services) else None


def discard(pid: str, rev: int) -> int:
    """"Batalkan perubahan": back to what students see."""
    with db.pool().connection() as conn:
        row = _open(conn, pid)
        if row['rev'] != rev:
            raise partners.Stale
        if not row['live']:
            raise NotLive
        row = partners.set_(conn, pid, draft=Jsonb(row['live']), rev=rev + 1, sent_at=None,
                            reject_reason=None)
        partners.mark_gone(conn, row)
    partners.delete_gone(pid)
    return row['rev']


def add_photo(pid: str, label: str, data: bytes) -> tuple[str, int]:
    return partners.add_photo(pid, label, data, check=check_open)


def add_certificate(pid: str, data: bytes) -> None:
    certificates.add(pid, data, check=check_open)


# ------------------------------------------------------------------ reading ---
def page(row: dict) -> dict:
    """Everything the shop's own page shows. Named fields only: the owner's
    notes and checks are not among them."""
    day = rules.today()
    live = partners.state(row) == 'live'
    with db.pool().connection() as conn:
        asked = requests.open_kinds(conn, row['id'])
        taps = partners.shop_taps_of(conn, row)
        waiting = certificates.waiting_of(conn, [row]).get(row['id'])
    on = row['live'] and row['live']['pricesOn']
    return {
        'state': partners.state(row), 'canEdit': can_edit(row), 'rev': row['rev'],
        'draft': row['draft'], 'live': row['live'],
        'card': rules.public_card(row, day) if live else None,
        'sentAt': row['sent_at'], 'rejectReason': row['reject_reason'],
        'missing': missing(row, row['draft'], waiting),
        'certificate': certificates.look(row, waiting, day),  # never the file or a link to it
        'askPrices': bool(live and on and not prices_waiting(row) and
                          day >= rules.add_months(date.fromisoformat(on),
                                                  rules.PRICES_CHECK_MONTHS)),
        **closings(row, day),
        'address': row['address'], 'lat': row['lat'], 'lon': row['lon'],
        'reach': row.get('reach'), 'loginPhone': row['contact_phone'],
        'plan': row['plan'], 'endsOn': row['ends_on'], 'endedOn': row['ended_on'],
        'requests': asked, **taps,
    }


def closing_ok(first: date, last: date) -> bool:
    day = rules.today()
    return first <= last and day <= last <= day + timedelta(days=LONGEST_CLOSING)
