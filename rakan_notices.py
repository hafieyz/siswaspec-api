"""The bell on a partner shop's own page. Design: the site repo,
docs/specs/shop-bell.md.

  * A notice says what happened. It is saved together with the owner's action
    (the same transaction): both, or neither.
  * Only the kind and the facts are kept; the page writes the words, in the
    shop's language. A message from the owner brings its own text.
  * ref names what a notice is about, once for each shop. That is what makes a
    reminder come only once, and lets the owner take an answer back.
  * Until the migration has run, nothing is saved and nothing else changes.
"""
from datetime import date, timedelta

from psycopg.types.json import Jsonb

import db
import rakan_certificates as certificates
import rakan_partners as partners
import rakan_rules as rules

KEEP_DAYS = 90
MOST = 100      # the newest ones, in the shop's list
SOON_DAYS = 30  # before a partnership or a certificate ends

# A new notice of the kind on the left makes these out of date. Where the shop
# has not opened them yet, they go away.
ANSWERS = {'live': ['rejected', 'hidden'], 'approved': ['rejected'], 'changed': ['changed'],
           'term': ['term', 'ending'], 'certAsk': ['certAsk'],
           'cert': ['certAsk', 'certSoon', 'certNo']}

_found = False


class Ended(Exception): pass
class NoLiveShops(Exception): pass


def _ready(conn) -> bool:
    """False until the migration has run."""
    global _found
    if not _found:
        _found = conn.execute("select to_regclass('partner_notices') as t").fetchone()['t'] is not None
    return _found


# -------------------------------------------------------- what admin does ---
def add(conn, pid: str, kind: str, ref: str | None = None, **facts) -> None:
    if not _ready(conn):
        return
    conn.execute('delete from partner_notices where partner_id = %s and seen_at is null '
                 'and kind = any(%s)', (pid, ANSWERS.get(kind, [])))
    conn.execute('insert into partner_notices (partner_id, kind, ref, facts) values (%s, %s, %s, %s) '
                 'on conflict (partner_id, ref) do nothing', (pid, kind, ref, Jsonb(facts)))


def forget_branch(conn, pid: str, bid: str) -> None:
    """What the shop has not read yet about one of its branches."""
    if _ready(conn):
        conn.execute("delete from partner_notices where partner_id = %s and seen_at is null "
                     "and facts->>'branch' = %s", (pid, bid))


def take_back(conn, pid: str, ref: str) -> None:
    """The owner's undo, also of a notice that was read."""
    if _ready(conn):
        conn.execute('delete from partner_notices where partner_id = %s and ref = %s', (pid, ref))


# ----------------------------------------------------------- the shop's list ---
def of(pid: str) -> list[dict]:
    with db.pool().connection() as conn:
        rows = conn.execute(
            'select n.id, n.kind, n.facts, n.seen_at, n.created_at, m.title, m.body, m.title_en, '
            'm.body_en, m.go from partner_notices n left join partner_messages m on m.id = n.message_id '
            'where n.partner_id = %s order by n.id desc limit %s', (pid, MOST)).fetchall()
    return [{**(_words(r) if r['kind'] == 'message' else r['facts']), 'id': r['id'],
             'kind': r['kind'], 'at': r['created_at'], 'seen': r['seen_at'] is not None}
            for r in rows]


def _words(m: dict) -> dict:
    return {'ms': {'title': m['title'], 'text': m['body']},
            'en': {'title': m['title_en'], 'text': m['body_en']} if m['title_en'] else None,
            'go': m['go']}


def seen(pid: str, ids: list[int]) -> None:
    """By id, so one that arrives meanwhile stays new."""
    with db.pool().connection() as conn:
        conn.execute('update partner_notices set seen_at = now() '
                     'where partner_id = %s and id = any(%s) and seen_at is null', (pid, ids))


# ------------------------------------------------------ the owner's messages ---
def send(mid: str, to: str | None, ms: dict, en: dict | None, go: str | None) -> dict:
    """The page makes the id, so the same message sent again changes nothing."""
    with db.pool().connection() as conn:
        if to:
            row = partners.get(conn, to)
            if partners.state(row) == 'ended':
                raise Ended
            shops = [to]
        else:
            shops = [r['id'] for r in conn.execute('select * from partners').fetchall()
                     if partners.state(r) == 'live']
            if not shops:
                raise NoLiveShops
        en = en or {'title': None, 'text': None}
        made = conn.execute(
            'insert into partner_messages (id, partner_id, title, body, title_en, body_en, go, sent_to) '
            'values (%s, %s, %s, %s, %s, %s, %s, %s) on conflict (id) do nothing returning id',
            (mid, to, ms['title'], ms['text'], en['title'], en['text'], go, len(shops))).fetchone()
        if made:
            conn.execute("insert into partner_notices (partner_id, kind, message_id) "
                         "select unnest(%s::text[]), 'message', %s", (shops, mid))
        return _sent(conn, mid)[0]


def sent() -> list[dict]:
    with db.pool().connection() as conn:
        return _sent(conn)


def _sent(conn, mid: str | None = None) -> list[dict]:
    rows = conn.execute(
        'select m.*, count(n.seen_at)::int as read_by, max(n.seen_at) as read_at '
        'from partner_messages m left join partner_notices n on n.message_id = m.id '
        'where %(id)s::text is null or m.id = %(id)s group by m.id order by m.created_at desc, m.id',
        {'id': mid}).fetchall()
    return [{'id': m['id'], 'to': m['partner_id'], 'at': m['created_at'], **_words(m),
             'sentTo': m['sent_to'], 'readBy': m['read_by'], 'readAt': m['read_at']} for m in rows]


def delete(mid: str) -> str | None:
    """From every list, also where it was read. The shop it went to, or None."""
    with db.pool().connection() as conn:
        m = conn.execute('delete from partner_messages where id = %s returning partner_id',
                         (mid,)).fetchone()
    if m is None:
        raise partners.NotFound
    return m['partner_id']


# ------------------------------------------------------------ daily tidy-up ---
def remind(conn, day: date) -> None:
    """Once for each date, while a live card has 30 days or less left."""
    if not _ready(conn):
        return
    rows = [r for r in conn.execute('select * from partners').fetchall() if rules.is_live(r, day)]
    files = certificates.waiting_of(conn, rows)
    for r in rows:
        if r['ends_on'] - timedelta(days=SOON_DAYS) <= day <= r['ends_on']:
            add(conn, r['id'], 'ending', f"ends:{r['ends_on']}", on=str(r['ends_on']))
        ends = certificates.known(r) and r['cert_expires_on']
        if ends and r['id'] not in files and ends - timedelta(days=SOON_DAYS) <= day < ends:
            add(conn, r['id'], 'certSoon', f'certificate:{ends}', on=str(ends))


def delete_old(conn, day: date) -> None:
    if _ready(conn):
        for table in ('partner_notices', 'partner_messages'):
            conn.execute(f"delete from {table} where (created_at at time zone 'Asia/Kuala_Lumpur')::date "
                         '< %s - %s', (day, KEEP_DAYS))
