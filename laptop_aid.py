"""Laptop aid for students: the list, what OpenBot proposes, and what the owner
decides. Design: the site repo, docs/specs/laptop-aid.md.

  * Students see laptop_aids only. Nothing the bot sends gets there before the
    owner approves the version they looked at (rev). A daily check is the one
    thing it may say by itself: nothing changed, or the page is gone.
  * A proposal is a new aid, or the facts of one that changed. One change waits
    for each aid; a newer one takes its place.
  * Once the owner rejects one, nothing with the same dates and address is taken
    for that aid again.
  * Every write takes one lock. There are few of them, and it lets two that come
    at the same moment see each other.
"""
import secrets
from datetime import date, timedelta

from psycopg.types.json import Jsonb

import aid_rules as rules
import bot_key
import db
import rakan_rules
import shop_taps

KEY = bot_key.BotKey('admin_aid_key', 'ssa_')
MOST_A_DAY = 50    # so that a leaked key cannot flood the owner
MOST_WAITING = 60
_LOCK = 7_301_027  # any number no other module uses


class Gone(Exception): pass            # no such aid or proposal
class Stale(Exception): pass           # the owner looked at an older version
class AddressToCheck(Exception): pass  # not a .gov.my or .edu.my one, and nobody opened it


class Refused(Exception):
    """A proposal we don't keep, and why, for the bot."""
    def __init__(self, why: str, **more):
        self.why, self.more = why, more


# ----------------------------------------------------------------- helpers ---
def _one_at_a_time(conn) -> None:
    conn.execute('select pg_advisory_xact_lock(%s)', (_LOCK,))


def _aid(conn, aid_id: str) -> dict:
    row = conn.execute('select * from laptop_aids where id = %s', (aid_id,)).fetchone()
    if row is None:
        raise Gone
    return row


def _same(aid: dict, rows: list[dict]) -> dict | None:
    """The one of these for the same students on the same page."""
    what = (aid['place'], aid['uni'], rules.same_page(aid['url']))
    return next((r for r in rows if what == (r['data']['place'], r['data']['uni'],
                                             rules.same_page(r['data']['url']))), None)


def _listed(conn, aid: dict) -> str | None:
    """The one we have already, hidden or not."""
    found = _same(aid, conn.execute('select id, data from laptop_aids').fetchall())
    return found and found['id']


def _key(whole: dict, aid_id: str | None) -> str:
    """What a rejected proposal is known by: whose aid, its dates and its address."""
    return '|'.join((aid_id or f"{whole['place']}|{whole['uni']}", whole['opens'] or '',
                     whole['closes'] or '', rules.same_page(whole['url'])))


def _whole(now: dict, change: dict) -> dict:
    """An aid with a change in it, if the two go together."""
    return rules.AidIn.model_validate({**now, **change}).kept()


def _new(now: dict, change: dict) -> dict:
    return {k: v for k, v in change.items() if now[k] != v}


# ------------------------------------------------------------------ the bot ---
def propose(sent: rules.ProposalIn) -> tuple[str, bool]:
    """Keep it for the owner. Its id, and whether it is one more that waits."""
    with db.pool().connection() as conn:
        _one_at_a_time(conn)
        if sent.aid:
            aid_id, data = None, sent.aid.kept()
            whole, listed = data, _listed(conn, data)
            if listed:
                raise Refused('already listed', id=listed)
        else:
            row = _aid(conn, sent.aidId)
            if row['hidden']:
                raise Refused('hidden')
            aid_id, data = row['id'], _new(row['data'], sent.set.kept())
            if not data:
                raise Refused('nothing new')
            whole = _whole(row['data'], data)
        if conn.execute('select 1 from aid_proposals where rejected_key = %s',
                        (_key(whole, aid_id),)).fetchone():
            raise Refused('rejected before')
        return _keep(conn, aid_id, data, sent.quote)


def _keep(conn, aid_id: str | None, data: dict, quote: str) -> tuple[str, bool]:
    waiting = conn.execute("select id, aid_id, data from aid_proposals where state = 'waiting'").fetchall()
    about = [p for p in waiting if p['aid_id'] == aid_id]
    old = next(iter(about), None) if aid_id else _same(data, about)
    day = rakan_rules.today()
    if old and old['data'] == data:  # the owner has this one already
        conn.execute('update aid_proposals set seen_on = %s where id = %s', (day, old['id']))
    elif old:
        conn.execute('update aid_proposals set data = %s, quote = %s, rev = rev + 1, sent_at = now(), '
                     'seen_on = %s where id = %s', (Jsonb(data), quote, day, old['id']))
    if old:
        return old['id'], False
    if len(waiting) >= MOST_WAITING:
        raise Refused('too many waiting')
    if conn.execute("select count(*) as n from aid_proposals where created_at > now() - interval '1 day'"
                    ).fetchone()['n'] >= MOST_A_DAY:
        raise Refused('too many today')
    pid = 'ap-' + secrets.token_hex(6)
    conn.execute('insert into aid_proposals (id, aid_id, data, quote, seen_on) values (%s, %s, %s, %s, %s)',
                 (pid, aid_id, Jsonb(data), quote, day))
    return pid, True


def check(aid_id: str, gone: bool) -> None:
    """The daily look at an aid's page. Gone turns the button off until it opens again."""
    with db.pool().connection() as conn:
        _one_at_a_time(conn)
        _aid(conn, aid_id)
        if gone:
            conn.execute('update laptop_aids set link_bad_at = coalesce(link_bad_at, now()) where id = %s',
                         (aid_id,))
        else:
            conn.execute('update laptop_aids set link_bad_at = null, checked_on = %s where id = %s',
                         (rakan_rules.today(), aid_id))


def for_bot() -> dict:
    """All it needs to know what is new: our list, what waits, and what was rejected."""
    day = rakan_rules.today()
    with db.pool().connection() as conn:
        aids = conn.execute('select * from laptop_aids order by created_at, id').fetchall()
        sent = conn.execute(
            'select p.*, a.data as now from aid_proposals p left join laptop_aids a on a.id = p.aid_id '
            "where p.state <> 'approved' order by p.sent_at desc, p.id limit 500").fetchall()

    def short(p: dict) -> dict:
        aid = {**(p['now'] or {}), **p['data']}
        return {k: aid[k] for k in ('place', 'uni', 'url', 'opens', 'closes')}
    return {
        'today': day.isoformat(), 'places': list(rules.PLACES), 'gives': rules.GIVES, 'who': rules.WHO,
        'aids': [{'id': a['id'], **a['data'], 'state': rules.state(a['data'], day), 'hidden': a['hidden'],
                  'checked': a['checked_on'].isoformat(), 'linkBad': a['link_bad_at'] is not None}
                 for a in aids],
        'waiting': [{'aidId': p['aid_id'], **short(p)} for p in sent if p['state'] == 'waiting'],
        'rejected': [short(p) for p in sent if p['state'] == 'rejected' and not p['aid_id']],
        'rejectedChanges': [{'aidId': p['aid_id'], 'set': p['data']} for p in sent
                            if p['state'] == 'rejected' and p['aid_id']]}


# ---------------------------------------------------------------- the owner ---
def _insert(conn, data: dict, checked: date) -> str:
    aid_id = 'aid-' + secrets.token_hex(6)
    conn.execute('insert into laptop_aids (id, data, checked_on) values (%s, %s, %s)',
                 (aid_id, Jsonb(data), checked))
    return aid_id


def _ask_address(url: str, now: dict | None) -> bool:
    """Has somebody to open this address first? Not one the owner approved before."""
    return not rules.official(url) and (now is None or now['url'] != url)


def approve(pid: str, rev: int, checked: bool, edited: rules.AidIn | None) -> str:
    """Put it on the page, as it was sent or as the owner corrected it. The aid's id."""
    with db.pool().connection() as conn:
        _one_at_a_time(conn)
        p = _waiting(conn, pid, rev)
        now = _aid(conn, p['aid_id']) if p['aid_id'] else None
        data = edited.kept() if edited else _whole(now['data'] if now else {}, p['data'])
        if _ask_address(data['url'], now and now['data']) and not checked:
            raise AddressToCheck
        if now is None:
            listed = _listed(conn, data)
            if listed:  # the owner added it by hand meanwhile
                raise Refused('already listed', id=listed)
            aid_id = _insert(conn, data, p['seen_on'])
        else:
            aid_id = now['id']
            conn.execute('update laptop_aids set data = %s, rev = rev + 1, checked_on = greatest('
                         'checked_on, %s), link_bad_at = case when %s then link_bad_at end where id = %s',
                         (Jsonb(data), p['seen_on'], data['url'] == now['data']['url'], aid_id))
        conn.execute("update aid_proposals set state = 'approved', decided_at = now(), aid_id = %s "
                     'where id = %s', (aid_id, pid))
        return aid_id


def reject(pid: str, rev: int) -> None:
    with db.pool().connection() as conn:
        _one_at_a_time(conn)
        p = _waiting(conn, pid, rev)
        # Against the details as they are now: the owner may have changed them since.
        now = _aid(conn, p['aid_id'])['data'] if p['aid_id'] else {}
        conn.execute("update aid_proposals set state = 'rejected', decided_at = now(), rejected_key = %s "
                     'where id = %s', (_key({**now, **p['data']}, p['aid_id']), pid))


def _waiting(conn, pid: str, rev: int) -> dict:
    p = conn.execute('select * from aid_proposals where id = %s', (pid,)).fetchone()
    if p is None:
        raise Gone
    if p['state'] != 'waiting' or p['rev'] != rev:
        raise Stale
    return p


def add(aid: rules.AidIn) -> str:
    with db.pool().connection() as conn:
        _one_at_a_time(conn)
        return _insert(conn, aid.kept(), rakan_rules.today())


def save(aid_id: str, rev: int, aid: rules.AidIn) -> None:
    """The owner has just looked at it, so the day, the link and the reports are settled."""
    with db.pool().connection() as conn:
        _one_at_a_time(conn)
        if _aid(conn, aid_id)['rev'] != rev:
            raise Stale
        data = aid.kept()
        conn.execute('update laptop_aids set data = %s, rev = rev + 1, checked_on = %s, link_bad_at = null '
                     'where id = %s', (Jsonb(data), rakan_rules.today(), aid_id))
        conn.execute('delete from aid_reports where aid_id = %s', (aid_id,))
        # A change that waits was written against the older details.
        for p in conn.execute("select id, data from aid_proposals where aid_id = %s and state = 'waiting'",
                              (aid_id,)).fetchall():
            left = _new(data, p['data'])
            if left:
                conn.execute('update aid_proposals set data = %s, rev = rev + 1 where id = %s',
                             (Jsonb(left), p['id']))
            else:
                conn.execute('delete from aid_proposals where id = %s', (p['id'],))


def hide(aid_id: str, hidden: bool) -> None:
    """Hiding also settles what students reported and the change that waits."""
    with db.pool().connection() as conn:
        _one_at_a_time(conn)
        _aid(conn, aid_id)
        conn.execute('update laptop_aids set hidden = %s, rev = rev + 1 where id = %s', (hidden, aid_id))
        if hidden:
            conn.execute('delete from aid_reports where aid_id = %s', (aid_id,))
            conn.execute("delete from aid_proposals where aid_id = %s and state = 'waiting'", (aid_id,))


def is_right(aid_id: str) -> None:
    """"Maklumat salah?" was looked at, and nothing is wrong."""
    with db.pool().connection() as conn:
        _aid(conn, aid_id)
        conn.execute('delete from aid_reports where aid_id = %s', (aid_id,))


def for_owner() -> dict:
    day = rakan_rules.today()
    with db.pool().connection() as conn:
        rows = conn.execute(
            'select a.*, (select count(*) from aid_reports r where r.aid_id = a.id) as reports, '
            '(select min(created_at) from aid_reports r where r.aid_id = a.id) as reported_at, '
            "coalesce((select jsonb_object_agg(kind, n) from (select kind, sum(count) as n from aid_taps t "
            'where t.aid_id = a.id and t.day >= %s group by kind) k), %s) as taps '
            'from laptop_aids a order by a.created_at desc, a.id', (day.replace(day=1), Jsonb({}))).fetchall()
        sent = conn.execute("select * from aid_proposals where state = 'waiting' "
                            'order by sent_at, id').fetchall()
    now = {a['id']: a['data'] for a in rows}
    waiting = []
    for p in sent:
        whole = {**now.get(p['aid_id'], {}), **p['data']}
        waiting.append({'id': p['id'], 'rev': p['rev'], 'aidId': p['aid_id'], 'aid': whole,
                        'set': p['data'] if p['aid_id'] else None, 'quote': p['quote'],
                        'official': rules.official(whole['url']), 'sentAt': p['sent_at'],
                        'askAddress': _ask_address(whole['url'], now.get(p['aid_id']))})
    return {
        'aids': [{'id': a['id'], 'rev': a['rev'], **a['data'], 'hidden': a['hidden'],
                  'state': rules.state(a['data'], day), 'tooOld': rules.too_old(a['data'], day),
                  'checked': a['checked_on'], 'unchecked': _unchecked(a, day),
                  'official': rules.official(a['data']['url']), 'linkBadAt': a['link_bad_at'],
                  'reports': a['reports'], 'reportedAt': a['reported_at'],
                  'taps': {'page': 0, 'whatsapp': 0, **a['taps']}} for a in rows],
        'waiting': waiting}


# ------------------------------------------------------------- the students ---
def public() -> list[dict]:
    """Named fields only: no copied sentence, no taps and no reports."""
    day = rakan_rules.today()
    with db.pool().connection() as conn:
        rows = conn.execute('select id, data, checked_on, link_bad_at from laptop_aids where not hidden '
                            'order by created_at, id').fetchall()
    return [{'id': a['id'], **{k: a['data'][k] for k in rules.AidIn.model_fields},
             'checked': a['checked_on'], 'linkBad': a['link_bad_at'] is not None}
            for a in rows if not rules.too_old(a['data'], day)]


def report(aid_id: str, reporter: str) -> None:
    """One for each visitor, as a scrambled code. It hides nothing by itself."""
    with db.pool().connection() as conn:
        if _aid(conn, aid_id)['hidden']:
            raise Gone
        conn.execute('insert into aid_reports (aid_id, reporter) values (%s, %s) on conflict do nothing',
                     (aid_id, reporter))


def tap(aid_id: str, kind: str, ip: str) -> None:
    """One total for each aid, button and day, like the shops' buttons."""
    day = rakan_rules.today()

    def count() -> bool:
        with db.pool().connection() as conn:
            return conn.execute(
                'insert into aid_taps (day, aid_id, kind, count) '
                'select %s, id, %s, 1 from laptop_aids where id = %s and not hidden '
                'on conflict (day, aid_id, kind) do update set count = aid_taps.count + 1',
                (day, kind, aid_id)).rowcount == 1
    shop_taps.up_to_cap(f'{day}|{aid_id}|{kind}', ip, count)


# ------------------------------------------------------------------ notices ---
def _unchecked(a: dict, day: date) -> bool:
    """Open, and nobody looked at its page for too long. Also how a stopped bot shows."""
    return (not a['hidden'] and rules.state(a['data'], day) == 'open'
            and a['checked_on'] < day - timedelta(days=rules.CHECK_DAYS))


def to_tell(conn, day: date) -> dict:
    """What the owner should hear about, for bot_notices.py."""
    rows = conn.execute(
        "select a.*, a.data->>'place' as place, a.data->>'uni' as uni, (select min(created_at) "
        'from aid_reports r where r.aid_id = a.id) as reported_at from laptop_aids a where not hidden '
        'order by checked_on, id').fetchall()
    waiting = conn.execute(
        "select p.id, p.aid_id, p.sent_at, coalesce(a.data, p.data)->>'place' as place, "
        "coalesce(a.data, p.data)->>'uni' as uni from aid_proposals p left join laptop_aids a "
        "on a.id = p.aid_id where p.state = 'waiting' order by p.sent_at, p.id").fetchall()
    return {'waiting': waiting, 'reported': [a for a in rows if a['reported_at']],
            'broken': [a for a in rows if a['link_bad_at']],
            'old': [a for a in rows if _unchecked(a, day) and not a['link_bad_at']]}
