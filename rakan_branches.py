"""The branches of a partner shop, besides its main one. Design: the site repo,
docs/specs/shop-branches.md.

  * The partner's row is the main branch and holds what all of them share: name,
    services, prices, offer, links, login, certificate and term. A branch has its
    own area, address, position, hours, phone, WhatsApp, photos and closed days.
  * draft and live work as on partners. From the shop, hours and phone go into
    both at once; the rest waits in draft (sent_at) until the owner approves
    the version they looked at (rev), or rejects it with a reason.
  * Students see a branch only while its shop is live too, so hiding or ending a
    shop takes its branches along without touching them.
  * Every write locks the partner's row. What puts a branch on the site, or moves
    it, also takes the lock of rakan_partners.one_at_a_time and counts after it.
  * Until the migration has run, no shop has branches and the rest works.
"""
import secrets
from datetime import date

from psycopg.types.json import Jsonb

import db
import rakan_notices as notices
import rakan_partners as partners
import rakan_rules as rules
import rakan_shop as shop

MOST = 5         # besides the main branch
MOST_FILES = 40  # photos one shop can hold: 5 branches with 3, twice, and some not sent
KEEP_HOURS = 24  # a photo that was uploaded but never sent

_found = False


class Gone(Exception): pass         # not there, or another shop's
class TooMany(Exception): pass
class SameArea(Exception): pass
class HasBranches(Exception): pass  # a shop without premises can't have any


def ready(conn) -> bool:
    """False until the migration has run."""
    global _found
    if not _found:
        _found = conn.execute("select to_regclass('partner_branches') as t").fetchone()['t'] is not None
    return _found


# ----------------------------------------------------------------- reading ---
def of(conn, pid: str | None = None) -> dict[str, list[dict]]:
    """Each partner's branches, oldest first. One partner's, or everyone's."""
    out: dict[str, list[dict]] = {}
    if ready(conn):
        for b in conn.execute('select * from partner_branches where %s::text is null or partner_id = %s '
                              'order by created_at, id', (pid, pid)).fetchall():
            out.setdefault(b['partner_id'], []).append(b)
    return out


def look(b: dict, day: date) -> dict:
    """What the shop and the owner see of one."""
    return {'id': b['id'], 'rev': b['rev'],
            'state': 'live' if b['live'] else 'waiting' if b['sent_at'] else 'rejected',
            'draft': b['draft'], 'live': b['live'], 'sentAt': b['sent_at'],
            'reason': b['reject_reason'], **shop.closings(b, day)}


def public(b: dict, row: dict, day: date) -> dict:
    """What students see of one: named fields only, so never its address."""
    live = b['live']
    return {'id': b['id'], 'shopId': b['shop_id'],
            **{k: live[k] for k in ('lat', 'lon', 'place', 'hours', 'phone', 'photos')},
            'whatsapp': live['whatsapp'] or row['live']['whatsapp'],
            'closedUntil': rules.closed_until(b, day)}


def photo_ids(b: dict, *versions: str) -> set[str]:
    return {p['id'] for v in versions if b[v] for p in b[v]['photos']}


# ----------------------------------------------------------------- helpers ---
def _live_shop(conn, pid: str) -> dict:
    """The partner, locked. Only one that students see, at a place of its own."""
    row = partners.get(conn, pid)
    if partners.state(row) in ('ended', 'stopped'):
        raise shop.Ended
    if partners.state(row) != 'live':
        raise shop.NotLive
    if row.get('reach'):
        raise partners.WrongPlace
    return row


def _get(conn, pid: str, bid: str) -> dict:
    b = conn.execute('select * from partner_branches where id = %s and partner_id = %s for update',
                     (bid, pid)).fetchone()
    if b is None:
        raise Gone
    return b


def _set(conn, bid: str, **values) -> dict:
    # Column names come only from this file.
    cols = ', '.join(f'{k} = %({k})s' for k in values)
    return conn.execute(f'update partner_branches set {cols} where id = %(bid)s returning *',
                        {**values, 'bid': bid}).fetchone()


def _area(place: str) -> str:
    return rules.area(place).casefold()


def _fit(conn, row: dict, values: dict, old: dict | None = None) -> dict:
    """A branch's details as we keep them, once they go with the shop's other places."""
    others = [b for b in of(conn, row['id']).get(row['id'], []) if not old or b['id'] != old['id']]
    if not old and len(others) >= MOST:
        raise TooMany
    taken = [row['live']['place'], *(b[v]['place'] for b in others for v in ('draft', 'live') if b[v])]
    if not (old and values['place'] == old['draft']['place']) and _area(values['place']) in map(_area, taken):
        raise SameArea
    known = {r['id'] for r in conn.execute('select id from partner_branch_photos where partner_id = %s '
                                           'and not gone', (row['id'],)).fetchall()}
    if not {p['id'] for p in values['photos']} <= known:
        raise partners.UnknownPhoto
    main = values['whatsapp'] == row['live']['whatsapp']
    return {**values, 'whatsapp': None if main else values['whatsapp']}


def _insert(conn, pid: str, draft: dict, **values) -> dict:
    bid = 'br-' + secrets.token_hex(6)
    conn.execute('insert into partner_branches (id, partner_id, draft) values (%s, %s, %s)',
                 (bid, pid, Jsonb(draft)))
    return _set(conn, bid, **values)


def _tell(conn, b: dict, kind: str, **facts) -> None:
    """The shop's bell. An unread notice about this branch is out of date now."""
    notices.forget_branch(conn, b['partner_id'], b['id'])
    notices.add(conn, b['partner_id'], kind, branch=b['id'],
                place=(b['live'] or b['draft'])['place'], **facts)


# -------------------------------------------------------- what a shop does ---
def add(pid: str, values: dict) -> str:
    with db.pool().connection() as conn:
        row = _live_shop(conn, pid)
        values = _fit(conn, row, values)
        if not values['photos']:
            raise partners.NotReady(['photos'])
        return _insert(conn, pid, values, sent_at=rules.now())['id']


def save(pid: str, bid: str, rev: int, values: dict) -> None:
    """Hours and phone at once; the rest is sent to the owner."""
    with db.pool().connection() as conn:
        row = _live_shop(conn, pid)
        b = _get(conn, pid, bid)
        if b['rev'] != rev:
            raise partners.Stale
        draft, live, now = _fit(conn, row, values, b), b['live'], {}
        if not draft['photos'] and (not live or live['photos']):
            raise partners.NotReady(['photos'])  # the owner may have added it without one
        if live:
            now = {k: draft[k] for k in ('hours', 'phone')}
            live = {**live, **now}
        if draft == live:
            sent_at = None
        elif b['sent_at'] and draft == {**b['draft'], **now}:
            sent_at = b['sent_at']  # what waits is still the same
        else:
            sent_at = rules.now()
        _set(conn, bid, draft=Jsonb(draft), live=Jsonb(live) if live else None, rev=rev + 1,
             sent_at=sent_at, reject_reason=None)
        _drop_unused(conn, pid, photo_ids(b, 'draft'))
    delete_gone(pid)


def discard(pid: str, bid: str, rev: int) -> None:
    """"Batalkan perubahan": back to what students see."""
    with db.pool().connection() as conn:
        _live_shop(conn, pid)
        b = _get(conn, pid, bid)
        if not b['live']:
            raise shop.NotLive
        if b['rev'] != rev:
            raise partners.Stale
        _set(conn, bid, draft=Jsonb(b['live']), rev=rev + 1, sent_at=None, reject_reason=None)
        _drop_unused(conn, pid, photo_ids(b, 'draft'))
    delete_gone(pid)


def close(pid: str, bid: str, change) -> None:
    """change: the row as it is, to its new closed days (rakan_shop.shut_today...)."""
    with db.pool().connection() as conn:
        _live_shop(conn, pid)
        b = _get(conn, pid, bid)
        if not b['live']:
            raise shop.NotLive
        _set(conn, bid, **change(b))


def remove(pid: str, bid: str, by_owner: bool = False) -> None:
    """At once. The owner may also do it while the shop is hidden or ended: a full
    campus near a branch would keep the shop from coming back."""
    with db.pool().connection() as conn:
        row = partners.get(conn, pid)
        if not by_owner:
            shop.check_open(row)
        b = _get(conn, pid, bid)
        if by_owner:
            _tell(conn, b, 'branchEdited', how='removed')
        else:
            notices.forget_branch(conn, pid, bid)
        conn.execute('delete from partner_branches where id = %s', (bid,))
        _drop_unused(conn, pid, photo_ids(b, 'draft', 'live'))
    delete_gone(pid)


# ------------------------------------------------------ what the owner does ---
def approve(pid: str, bid: str, rev: int, lat: float | None, lon: float | None,
            shop_id: str | None) -> None:
    """lat and lon: where the owner puts the pin; none keeps the shop's own."""
    with db.pool().connection() as conn:
        partners.one_at_a_time(conn)
        row = _live_shop(conn, pid)
        b = _get(conn, pid, bid)
        if b['rev'] != rev:
            raise partners.Stale
        if not b['sent_at']:
            raise Gone
        draft = b['draft'] if lat is None else {**b['draft'], 'lat': lat, 'lon': lon}
        new = _set(conn, bid, draft=Jsonb(draft), live=Jsonb(draft), shop_id=shop_id, rev=rev + 1,
                   sent_at=None)
        partners.check_places(conn, row)
        _tell(conn, new, 'branchChanged' if b['live'] else 'branch')
        _drop_unused(conn, pid, photo_ids(b, 'live'))
    delete_gone(pid)


def reject(pid: str, bid: str, rev: int, reason: str) -> None:
    """What the shop filled in stays, to be put right and sent again."""
    with db.pool().connection() as conn:
        partners.get(conn, pid)
        b = _get(conn, pid, bid)
        if b['rev'] != rev:
            raise partners.Stale
        if not b['sent_at']:
            raise Gone
        _set(conn, bid, sent_at=None, reject_reason=reason, rev=rev + 1)
        _tell(conn, b, 'branchNo', reason=reason, first=not b['live'])


def add_by_owner(pid: str, values: dict, shop_id: str | None) -> str:
    """On the site at once. A photo is asked of the shop only."""
    with db.pool().connection() as conn:
        partners.one_at_a_time(conn)
        row = _live_shop(conn, pid)
        values = _fit(conn, row, values)
        b = _insert(conn, pid, values, live=Jsonb(values), shop_id=shop_id)
        partners.check_places(conn, row)
        _tell(conn, b, 'branchEdited', how='added')
        return b['id']


def save_by_owner(pid: str, bid: str, rev: int, values: dict, shop_id: str | None) -> None:
    """On the site at once, also one that was rejected. Never over a change that
    waits: that one is approved or rejected first."""
    with db.pool().connection() as conn:
        partners.one_at_a_time(conn)
        row = _live_shop(conn, pid)
        b = _get(conn, pid, bid)
        if b['rev'] != rev or b['sent_at']:
            raise partners.Stale
        values = _fit(conn, row, values, b)
        new = _set(conn, bid, draft=Jsonb(values), live=Jsonb(values), shop_id=shop_id, rev=rev + 1,
                   reject_reason=None)
        partners.check_places(conn, row)
        _tell(conn, new, 'branchEdited', how='changed')
        _drop_unused(conn, pid, photo_ids(b, 'draft', 'live'))
    delete_gone(pid)


def waiting(conn, day: date) -> list[tuple[dict, dict]]:
    """(partner, branch) for each one that waits for the owner, oldest first. A
    hidden or ended shop's branches wait until it is back."""
    rows = {r['id']: r for r in conn.execute("select * from partners where status = 'published'").fetchall()
            if rules.is_live(r, day)}
    found = [(rows[pid], b) for pid, all_ in of(conn).items() if pid in rows for b in all_ if b['sent_at']]
    return sorted(found, key=lambda x: (x[1]['sent_at'], x[1]['id']))


# ------------------------------------------------------------------ photos ---
_IN_USE = """exists (select 1 from partner_branches b where b.partner_id = f.partner_id and (
    b.draft->'photos' @> jsonb_build_array(jsonb_build_object('id', f.id))
    or b.live->'photos' @> jsonb_build_array(jsonb_build_object('id', f.id))))"""


def _drop_unused(conn, pid: str, ids: set[str]) -> None:
    conn.execute('update partner_branch_photos f set gone = true where partner_id = %s and id = any(%s) '
                 f'and not {_IN_USE}', (pid, list(ids)))


def drop_never_sent(conn) -> None:
    if ready(conn):
        conn.execute('update partner_branch_photos f set gone = true where not gone and '
                     f"created_at < now() - %s * interval '1 hour' and not {_IN_USE}", (KEEP_HOURS,))


def drop_all(conn, pid: str) -> None:
    """The shop is about to be deleted."""
    if ready(conn):
        conn.execute('update partner_branch_photos set gone = true where partner_id = %s', (pid,))


def delete_gone(pid: str | None = None) -> bool:
    return partners.delete_files('partner_branch_photos', lambda i: partners.keys(i).values(), pid)


def add_photo(pid: str, data: bytes) -> str:
    """Kept for a day, until a branch with it is sent."""
    def keep(conn, photo_id):
        _live_shop(conn, pid)
        held = conn.execute('select count(*) as n from partner_branch_photos where partner_id = %s '
                            'and not gone', (pid,)).fetchone()['n']
        if held >= MOST_FILES:
            raise partners.TooMany
        conn.execute('insert into partner_branch_photos (id, partner_id) values (%s, %s)',
                     (photo_id, pid))
    return partners.store_photo(data, keep)[0]
