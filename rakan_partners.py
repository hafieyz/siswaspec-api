"""Partner shops: from draft to live card to end.

  * draft and live are the same JSON shape (rakan_rules.Content). Only
    publish() writes live, so students never see half an edit.
  * The shop edits the same draft (rakan_shop.py). sent_at means it waits for
    the owner; publishing or rejecting clears it.
  * rev rises with every change to the draft. Saving or publishing with an
    older rev is refused, so two open tabs can't undo each other.
  * Whatever can make a card live, or move a live one, takes one lock and then
    counts, so a campus never gets more than MOST_PER_CAMPUS.
  * A photo is public only while it is in live. Off both versions, it is
    marked gone, its files are deleted, then its row. If the bucket is down,
    the row stays and the daily tidy-up tries again.
"""
import logging
import re
import secrets
import threading
from datetime import date, timedelta

from psycopg.errors import UndefinedTable, UniqueViolation
from psycopg.types.json import Jsonb

import db
import photo_image
import photo_store
import rakan_applications
import rakan_certificates as certificates
import rakan_login
import rakan_notices as notices
import rakan_requests
import rakan_rules as rules

log = logging.getLogger('siswaspec')

KEEP_MONTHS = 12  # after the end: then private details and photos are deleted
TAP_KINDS = ('open', 'code', 'whatsapp', 'directions', 'phone', 'website', 'social')
_LOCK = 20261225  # any fixed number: pg_advisory_xact_lock


class NotFound(Exception): pass
class Stale(Exception): pass
class Full(Exception): pass
class Taken(Exception): pass
class DatePassed(Exception): pass
class NotEnded(Exception): pass
class TooMany(Exception): pass
class UnknownPhoto(Exception): pass
class WrongPlace(Exception): pass  # premises for a shop without any, or the other way


class NotReady(Exception):
    def __init__(self, missing: list[str]):
        self.missing = missing


def keys(photo_id: str) -> dict[str, str]:
    return {size: f'partners/{photo_id}-{size}.webp' for size in ('full', 'card')}


# ------------------------------------------------------------------ helpers ---
def get(conn, pid: str) -> dict:
    """The partner, locked until the transaction ends."""
    row = conn.execute('select * from partners where id = %s for update', (pid,)).fetchone()
    if row is None:
        raise NotFound
    return row


def set_(conn, pid: str, **values) -> dict:
    # Column names come only from this file.
    cols = ', '.join(f'{k} = %({k})s' for k in values)
    try:
        return conn.execute(f'update partners set {cols} where id = %(pid)s returning *',
                            {**values, 'pid': pid}).fetchone()
    except UniqueViolation:
        raise Taken


def one_at_a_time(conn) -> None:
    conn.execute('select pg_advisory_xact_lock(%s)', (_LOCK,))


def _check_room(conn, row: dict, count_drafts: bool = False) -> None:
    """Full when a campus this shop serves would have more than its share."""
    day = rules.today()

    def holds(r):
        return rules.is_live(r, day) or (count_drafts and r['status'] == 'draft')
    if not holds(row):
        return
    others = [rules.campuses_of(r) for r in conn.execute(
        "select * from partners where status <> 'ended' and id <> %s", (row['id'],)).fetchall()
        if holds(r)]
    for campus in rules.campuses_of(row):
        if sum(campus in served for served in others) >= rules.MOST_PER_CAMPUS:
            raise Full


def _tap_id(row: dict) -> str:
    return row['shop_id'] or row['id']


def _json(reach: dict | None) -> Jsonb | None:
    return Jsonb(reach) if reach else None


# ----------------------------------------------------------- make and change ---
def _insert(conn, d: dict, draft: dict, agreed_on: date, address_checked: bool) -> str:
    """address_checked may be False only without premises: then the address is
    checked with the certificate."""
    pid = 'rk-' + secrets.token_hex(6)
    day = rules.today()
    try:
        row = conn.execute(
            'insert into partners (id, shop_id, contact_name, contact_phone, ssm, ssm_key, '
            'address, lat, lon, reach, notes, agreed_on, ssm_checked_on, address_checked_on, draft) '
            'values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning *',
            (pid, d['shop_id'], d['contact_name'], d['contact_phone'], d['ssm'],
             rules.ssm_key(d['ssm']), d['address'], d['lat'], d['lon'], _json(d['reach']),
             d.get('notes', ''), agreed_on, day, day if address_checked else None,
             Jsonb(rules.stored(draft)))).fetchone()
    except UniqueViolation:
        raise Taken
    _check_room(conn, row, count_drafts=True)
    return pid


def approve(app_id: str, shop_id: str | None, lat: float | None, lon: float | None,
            campuses: list[str] | None, address_checked: bool) -> str:
    """Turn an application into a draft partner. The application is deleted:
    everything worth keeping has moved. The owner decides the position, or the
    campuses of a shop without premises."""
    with db.pool().connection() as conn:
        one_at_a_time(conn)
        a = conn.execute(
            "delete from partner_applications where id = %s returning *, "
            "(created_at at time zone 'Asia/Kuala_Lumpur')::date as sent_on", (app_id,)).fetchone()
        if a is None:
            raise NotFound
        reach = decided(a.get('reach'), campuses)
        draft = rules.Content(
            name=a['shop_name'], place=a['area'], whatsapp=a['contact_phone'],
            services=[{'key': k} for k in a['services']])
        return _insert(conn, {**a, 'shop_id': shop_id, 'lat': lat, 'lon': lon, 'reach': reach},
                       draft.model_dump(mode='json'), a['sent_on'], address_checked)


def decided(asked: dict | None, campuses: list[str] | None) -> dict | None:
    """The reach the owner approves: the shop's ways, at the owner's campuses."""
    if bool(asked) != bool(campuses):
        raise WrongPlace
    return {'ways': asked['ways'], 'campuses': campuses} if asked else None


def create(details: dict, agreed_on: date, address_checked: bool,
           certificate: dict | None = None) -> str:
    """certificate: {'expires_on': a date or None} when the owner has seen one."""
    with db.pool().connection() as conn:
        one_at_a_time(conn)
        draft = rules.Content(whatsapp=details['contact_phone'])
        pid = _insert(conn, details, draft.model_dump(mode='json'), agreed_on, address_checked)
        if certificate:
            set_(conn, pid, **certificates.checked(details, certificate['expires_on'],
                                                   address_checked))
        return pid


def save_details(pid: str, details: dict) -> None:
    with db.pool().connection() as conn:
        one_at_a_time(conn)
        old = get(conn, pid)
        day = rules.today()
        checked = {}
        if details['ssm'] != old['ssm']:
            checked['ssm_checked_on'] = day
        if any(details[k] != old[k] for k in ('address', 'lat', 'lon')):
            checked['address_checked_on'] = day
        if details['ssm'] != old['ssm'] and certificates.known(old):
            checked.update(certificates.FORGET)  # it was for the old number
            if details['reach']:
                checked['address_checked_on'] = None
        row = set_(conn, pid, **{**details, 'reach': _json(details['reach'])},
                   ssm_key=rules.ssm_key(details['ssm']), **checked,
                   **card_numbers(old, details['contact_phone']))
        _check_room(conn, row)
        if state(row) == 'live' and any(row[k] != old[k] for k in ('address', 'lat', 'lon', 'reach')):
            notices.add(conn, pid, 'changed')
        if details['contact_phone'] != old['contact_phone']:
            changed_number(conn, old, row)


def move(conn, pid: str, place: str, address: str | None = None, lat: float | None = None,
         lon: float | None = None, reach: dict | None = None) -> None:
    """A new address, or a new reach, for the draft and the live card at once.
    Call with one_at_a_time held: a campus it now serves may be full."""
    row = get(conn, pid)
    values = {v: Jsonb({**row[v], 'place': place}) for v in ('draft', 'live') if row[v]}
    if reach:
        values['shop_id'] = None  # its listing on the map is a shop it no longer has
    if address or row['address']:  # only other campuses: no address was checked
        values['address_checked_on'] = rules.today()
    _check_room(conn, set_(conn, pid, address=address, lat=lat, lon=lon, reach=_json(reach),
                           rev=row['rev'] + 1, **values))


def card_numbers(row: dict, phone: str) -> dict:
    """The columns that go along with a new login number: a number on the card
    that was the same one follows it. Any other number stays."""
    values = {}
    for version in ('draft', 'live'):
        card = row[version] or {}
        same = [k for k in ('whatsapp', 'phone') if card.get(k) == row['contact_phone'] != phone]
        if same:
            values[version] = Jsonb({**card, **dict.fromkeys(same, phone)})
            values['rev'] = row['rev'] + 1
    return values


def change_number(conn, pid: str, phone: str) -> None:
    old = get(conn, pid)
    changed_number(conn, old, set_(conn, pid, contact_phone=phone, **card_numbers(old, phone)))


def changed_number(conn, old: dict, row: dict) -> None:
    """The number is the login. A link sent to the old one stops working, and a
    request for this very number is answered. Whoever is logged in stays so."""
    conn.execute('delete from partner_links where partner_id = %s', (row['id'],))
    rakan_requests.number_done(conn, row['id'], row['contact_phone'])
    if row['password_hash']:
        rakan_login.check_number_free(conn, row)
        card = old['live'] or old['draft']
        notices.add(conn, row['id'], 'number', card=card['whatsapp'] == old['contact_phone'])


def save_draft(pid: str, rev: int, content: rules.Content) -> int:
    with db.pool().connection() as conn:
        if get(conn, pid)['rev'] != rev:
            raise Stale
        draft = rules.stored(content.model_dump(mode='json'))
        check_photos(conn, pid, draft['photos'])
        row = set_(conn, pid, draft=Jsonb(draft), rev=rev + 1)
        mark_gone(conn, row)
    delete_gone(pid)
    return row['rev']


def changed_parts(row: dict) -> list[str]:
    """What the draft has that students don't see yet. None before going live."""
    return [k for k in ('name', 'photos', 'services', 'offer', 'links')
            if row['live'] and row['draft'].get(k) != row['live'].get(k)]


def reject(pid: str, rev: int, reason: str | None) -> None:
    """Answer the shop's changes with a reason, or put them back in the list
    (undo) with none. Draft and live stay as they are."""
    with db.pool().connection() as conn:
        row = get(conn, pid)
        if row['rev'] != rev:
            raise Stale
        if row['status'] == 'ended' or not (row['sent_at'] if reason else row['reject_reason']):
            raise NotFound
        set_(conn, pid, sent_at=None if reason else rules.now(), reject_reason=reason)
        if reason:
            notices.add(conn, pid, 'rejected', f'changes:{rev}', reason=reason,
                        parts=changed_parts(row), first=state(row) != 'live')
        else:
            notices.take_back(conn, pid, f'changes:{rev}')


def missing_for(row: dict) -> list[str]:
    """What the owner still needs to publish. A card that is live already is
    never held back by its certificate."""
    out = rules.missing(rules.Content(**row['draft']))
    if state(row) != 'live' and not certificates.ok(row, rules.today()):
        out.append('certificate')
    return out


def publish(pid: str, rev: int) -> None:
    with db.pool().connection() as conn:
        one_at_a_time(conn)
        row = get(conn, pid)
        if row['rev'] != rev:
            raise Stale
        missing = missing_for(row)
        if missing:
            raise NotReady(missing)
        day = rules.today()
        ends = row['ends_on'] or rules.add_months(day, rules.FREE_MONTHS)
        if day > ends + timedelta(days=rules.EXTRA_DAYS):
            raise DatePassed
        if row['status'] == 'ended' and row['password_hash']:
            rakan_login.check_number_free(conn, {**row, 'status': 'published'})
        if state(row) != 'live':
            notices.add(conn, pid, 'live')
        elif row['sent_at'] and changed_parts(row):
            notices.add(conn, pid, 'approved', parts=changed_parts(row))
        elif row['sent_at'] or row['draft'] != row['live']:
            notices.add(conn, pid, 'changed')
        conn.execute('update partners set published_at = now() where id = %s', (pid,))
        row = set_(conn, pid, status='published', live=Jsonb(row['draft']), ended_on=None,
                   starts_on=row['starts_on'] or day, ends_on=ends,
                   sent_at=None, reject_reason=None)
        _check_room(conn, row)
        mark_gone(conn, row)
    delete_gone(pid)


def hide(pid: str) -> None:
    """Off the site, dates kept. An ended partner stays ended."""
    with db.pool().connection() as conn:
        row = get(conn, pid)
        if state(row) == 'live':
            notices.add(conn, pid, 'hidden')
        if row['status'] == 'published':
            mark_gone(conn, set_(conn, pid, status='draft', live=None))
    delete_gone(pid)


def end(pid: str, on: date | None = None) -> None:
    with db.pool().connection() as conn:
        row = get(conn, pid)
        if row['status'] != 'ended':
            mark_gone(conn, set_(conn, pid, status='ended', live=None, sent_at=None,
                                  ended_on=on or rules.today()))
            certificates.drop(conn, row)
    delete_gone(pid)
    certificates.delete_gone(pid)


def set_term(pid: str, plan: str, amount_rm: int | None, paid_on: date | None,
             ends_on: date) -> None:
    with db.pool().connection() as conn:
        one_at_a_time(conn)
        old = get(conn, pid)
        row = set_(conn, pid, plan=plan, amount_rm=amount_rm, paid_on=paid_on, ends_on=ends_on)
        _check_room(conn, row)
        if state(row) == 'live' and ends_on != old['ends_on']:
            notices.add(conn, pid, 'term', on=str(ends_on), earlier=ends_on < old['ends_on'])


def delete(pid: str) -> None:
    """Files first, then everything we hold. StoreDown leaves the row."""
    with db.pool().connection() as conn:
        if get(conn, pid)['status'] != 'ended':
            raise NotEnded
        conn.execute('update partner_photos set gone = true where partner_id = %s', (pid,))
    if not (delete_gone(pid) and certificates.delete_gone(pid)):
        raise photo_store.StoreDown('files not deleted')
    with db.pool().connection() as conn:
        conn.execute("delete from partners where id = %s and status = 'ended'", (pid,))


# ------------------------------------------------------------------- photos ---
def check_photos(conn, pid: str, photos: list[dict]) -> None:
    known = {r['id'] for r in conn.execute(
        'select id from partner_photos where partner_id = %s and not gone', (pid,)).fetchall()}
    if not {p['id'] for p in photos} <= known:
        raise UnknownPhoto


def mark_gone(conn, row: dict) -> None:
    used = [p['id'] for version in (row['draft'], row['live']) if version
            for p in version['photos']]
    conn.execute('update partner_photos set gone = true where partner_id = %s and id <> all(%s)',
                 (row['id'], used))


def delete_gone(pid: str | None = None) -> bool:
    return delete_files('partner_photos', lambda i: keys(i).values(), pid)


def delete_files(table: str, names, pid: str | None) -> bool:
    """Delete the files, then the rows, of what is marked gone. False if any
    are left because the bucket could not be reached. table and names(id) come
    from our own code."""
    try:
        with db.pool().connection() as conn:
            ids = [r['id'] for r in conn.execute(
                f'select id from {table} where gone and (%s::text is null or partner_id = %s) '
                'limit 100', (pid, pid)).fetchall()]
    except UndefinedTable:  # certificates, before their migration
        return True
    if not ids:
        return True
    try:
        if not photo_store.enabled():
            raise photo_store.StoreDown('photos are off')
        photo_store.delete([name for i in ids for name in names(i)])
    except photo_store.StoreDown:
        log.warning('rakan: %s of %s not deleted yet; trying again tomorrow', len(ids), table)
        return False
    with db.pool().connection() as conn:
        conn.execute(f'delete from {table} where gone and id = any(%s)', (ids,))
    return True


def add_photo(pid: str, label: str, data: bytes, check=lambda row: None) -> tuple[str, int]:
    """Clean and store a photo and add it to the end of the draft."""
    full, card = photo_image.clean(data)
    photo_id = secrets.token_hex(16)
    names = keys(photo_id)
    saved = False
    try:
        photo_store.put(names['full'], full)
        photo_store.put(names['card'], card)
        with db.pool().connection() as conn:
            row = get(conn, pid)
            check(row)
            draft = row['draft']
            if len(draft['photos']) >= 5:
                raise TooMany
            draft['photos'].append({'id': photo_id, 'label': label})
            conn.execute('insert into partner_photos (id, partner_id) values (%s, %s)',
                         (photo_id, pid))
            row = set_(conn, pid, draft=Jsonb(draft), rev=row['rev'] + 1)
        saved = True
    finally:
        if not saved:
            try:
                photo_store.delete(list(names.values()))
            except photo_store.StoreDown:
                log.warning('rakan: unused files left in the bucket: %s', photo_id)
    return photo_id, row['rev']


def photo_urls(row: dict) -> dict:
    """Short-lived links for draft and live photos, for the owner and the shop."""
    if not photo_store.enabled():
        return {}
    shown = {p['id'] for v in (row['draft'], row['live']) if v for p in v['photos']}
    return {i: {size: photo_store.signed_url(name) for size, name in keys(i).items()}
            for i in shown}


def photo_url(pid: str, photo_id: str, size: str) -> str | None:
    """A short-lived link, only for a photo on a live card."""
    if not photo_store.enabled():
        return None
    card = live_card(pid)
    if card is None or photo_id not in [p['id'] for p in card['photos']]:
        return None
    return photo_store.signed_url(keys(photo_id)[size])


# ------------------------------------------------------------------ reading ---
def live_card(pid: str) -> dict | None:
    """What students see of one shop, or None when it is not live."""
    if not re.fullmatch(r'rk-[0-9a-f]{12}', pid):
        return None
    day = rules.today()
    with db.pool().connection() as conn:
        row = conn.execute('select * from partners where id = %s', (pid,)).fetchone()
    return rules.public_card(row, day) if row and rules.is_live(row, day) else None


def cards() -> dict:
    day = rules.today()
    with db.pool().connection() as conn:
        rows = conn.execute("select * from partners where status = 'published' "
                            'order by id').fetchall()
    live = [r for r in rows if rules.is_live(r, day)]
    return {'feePaid': any(r['plan'] == 'paid' for r in live),
            'partners': [rules.public_card(r, day) for r in live]}


def is_live_tap_id(tap_id: str) -> bool:
    """True when a live partner's taps are counted under this id."""
    with db.pool().connection() as conn:
        rows = conn.execute("select * from partners where status = 'published' "
                            'and coalesce(shop_id, id) = %s', (tap_id,)).fetchall()
    return any(rules.is_live(r, rules.today()) for r in rows)


def state(row: dict) -> str:
    if row['status'] != 'published':
        return row['status']
    return 'live' if rules.is_live(row, rules.today()) else 'stopped'


def for_owner() -> list[tuple[dict, dict, dict | None]]:
    """(partner, taps this and last month, certificate that waits), newest first."""
    this = rules.today().replace(day=1)
    last = rules.add_months(this, -1)
    with db.pool().connection() as conn:
        rows = conn.execute('select * from partners order by created_at desc, id').fetchall()
        taps = conn.execute(
            'select shop_id, kind, day >= %s as recent, sum(count)::int as n from shop_taps '
            'where day >= %s and shop_id = any(%s) group by 1, 2, 3',
            (this, last, [_tap_id(r) for r in rows])).fetchall()
        files = certificates.waiting_of(conn, rows)
    out = []
    for r in rows:
        totals = {m: dict.fromkeys(TAP_KINDS, 0) for m in ('thisMonth', 'lastMonth')}
        for t in taps:
            if t['shop_id'] == _tap_id(r):
                totals['thisMonth' if t['recent'] else 'lastMonth'][t['kind']] = t['n']
        out.append((r, totals, files.get(r['id'])))
    return out


def shop_taps_of(conn, row: dict) -> dict:
    """One shop's totals, for the shop itself. Only days when the listing was
    this partner's: it may have belonged to another before or after."""
    this = rules.today().replace(day=1)
    rows = conn.execute(
        'select kind, day >= %(this)s as recent, sum(count)::int as n from shop_taps '
        'where shop_id = %(shop)s and day >= greatest(%(last)s, '
        "(%(made)s at time zone 'Asia/Kuala_Lumpur')::date) "
        'and day <= coalesce(%(ended)s, day) group by 1, 2',
        {'this': this, 'last': rules.add_months(this, -1), 'shop': _tap_id(row),
         'made': row['created_at'], 'ended': row['ended_on']}).fetchall()
    totals = {m: dict.fromkeys(TAP_KINDS, 0) for m in ('thisMonth', 'lastMonth')}
    for t in rows:
        totals['thisMonth' if t['recent'] else 'lastMonth'][t['kind']] = t['n']
    return totals


def reminders(conn) -> dict:
    """The owner's to-do counts for the Overview."""
    day = rules.today()
    waiting = conn.execute("select count(*)::int as n from partner_applications "
                           "where status = 'new'").fetchone()['n']
    asked = conn.execute("select count(*)::int as n from partner_requests "
                         "where status = 'open'").fetchone()['n']
    rows = conn.execute("select * from partners where status <> 'ended'").fetchall()
    files = certificates.waiting_of(conn, rows)
    live = [r for r in rows if rules.is_live(r, day)]
    priced = [date.fromisoformat(r['live']['pricesOn']) for r in live if r['live']['pricesOn']]
    return {'waiting': waiting, 'requests': asked,
            'changes': sum(r['sent_at'] is not None for r in rows),
            'certificates': len(files) + sum(certificates.late(r, files.get(r['id']), day)
                                             for r in rows),
            'endingSoon': sum(r['ends_on'] <= day + timedelta(days=14) for r in live),
            'priceChecks': sum(day >= rules.add_months(d, rules.PRICES_CHECK_MONTHS)
                               for d in priced)}


# ------------------------------------------------------------ daily tidy-up ---
_kept_on: date | None = None
_kept_lock = threading.Lock()


def housekeeping_due() -> bool:
    """True once a day. There is no timer: a visit to the site starts it."""
    global _kept_on
    with _kept_lock:
        if _kept_on == rules.today():
            return False
        _kept_on = rules.today()
        return True


def housekeeping() -> None:
    """Delete what the privacy page says we no longer keep. Never raises."""
    try:
        day = rules.today()
        with db.pool().connection() as conn:
            rakan_applications.delete_old(conn, day)
            rows = conn.execute('select * from partners').fetchall()
            if rows and certificates.known(rows[0]):
                certificates.drop_old(conn, day)
        for r in rows:
            if r['status'] == 'draft':
                continue
            last_day = r['ended_on'] or r['ends_on'] + timedelta(days=rules.EXTRA_DAYS)
            if day > rules.add_months(last_day, KEEP_MONTHS):
                end(r['id'], last_day)
                try:
                    delete(r['id'])
                except photo_store.StoreDown:
                    pass  # logged; the row waits for tomorrow
        delete_gone()
        certificates.delete_gone()
        with db.pool().connection() as conn:
            rakan_login.delete_old(conn)
            rakan_requests.delete_old(conn, day)
        with db.pool().connection() as conn:
            notices.remind(conn, day)
            notices.delete_old(conn, day)
    except Exception:
        log.exception('rakan: daily tidy-up failed')
