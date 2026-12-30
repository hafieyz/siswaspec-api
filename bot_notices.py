"""What the owner's assistant (OpenBot) may tell the owner, and its key.

Design: docs/superpowers/specs/2026-12-25-openbot-notices-design.md.
  * The key opens GET /bot-api/notices and nothing else, and that route only
    reads. One key at a time; only its SHA-256 is stored.
  * The reply says what is true now. bot/notices.py, which runs at the owner's
    side, decides what is new and when to say it.
  * Never in a reply: a person's name, a phone number, the text of a post. A
    shop's name and area are written by strangers and read by an AI, so they
    are cut down to one plain line.
"""
import hashlib
import re
import secrets
import unicodedata
from datetime import date, datetime, timedelta, timezone

import db
import rakan_branches as branches
import rakan_certificates as certificates
import rakan_rules as rules
from admin_overview import MYT, _advisor, _panel

ADMIN = 'https://siswaspecs.com/admin'
KINDS = {'submission': 'ulasan', 'question': 'soalan', 'answer': 'jawapan'}
BALANCE = ('tanya-down', 'balance-low', 'balance-very-low')
LINE_MAX = 60
ASKS = {'password': 'lupa kata laluan', 'address': 'mahu tukar alamat',
        'number': 'mahu tukar nombor WhatsApp', 'continue': 'mahu sambung jadi rakan'}
MONTHS = ('Januari', 'Februari', 'Mac', 'April', 'Mei', 'Jun', 'Julai', 'Ogos', 'September',
          'Oktober', 'November', 'Disember')


def now() -> datetime:  # tests replace this
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------- key -----
def _hash(key: str) -> str:
    return hashlib.sha256(key.encode('utf-8', 'surrogatepass')).hexdigest()


def create_key() -> str:
    """A new key, in place of any older one. This is the only time it is seen."""
    key = 'ssb_' + secrets.token_urlsafe(32)
    with db.pool().connection() as conn:
        conn.execute(
            'insert into admin_bot_key (id, key_hash) values (1, %s) on conflict (id) do update '
            'set key_hash = excluded.key_hash, created_at = now(), last_used_at = null',
            (_hash(key),))
    return key


def revoke_key() -> bool:
    with db.pool().connection() as conn:
        return conn.execute('delete from admin_bot_key').rowcount == 1


def key_state() -> dict | None:
    with db.pool().connection() as conn:
        return conn.execute('select created_at, last_used_at from admin_bot_key').fetchone()


def use_key(authorization: str | None) -> bool:
    """True for the current key, and remembers when it was used."""
    scheme, _, key = (authorization or '').partition(' ')
    with db.pool().connection() as conn:
        # Looked up by hash, so the time taken says nothing about the key.
        return conn.execute(
            'update admin_bot_key set last_used_at = now() where key_hash = %s returning 1',
            (_hash(key) if scheme.lower() == 'bearer' else '',)).fetchone() is not None


# --------------------------------------------------------------- notices -----
def one_line(value: str) -> str:
    """Plain words only: no line breaks, links, markup or hidden characters."""
    text = ''.join(c for c in unicodedata.normalize('NFC', value)
                   if unicodedata.category(c) != 'Cf')
    text = re.sub(r"[^\w\s&.,'’-]|_", ' ', text)
    text = re.sub(r'(?<=\w)\.(?=\w)', ' ', text)  # evil.example is no link
    text = ' '.join(text.split())
    if not text:
        return 'tanpa nama'
    return text if len(text) <= LINE_MAX else text[:LINE_MAX - 1] + '…'


def _notice(id_: str, text: str, page: str) -> dict:
    return {'id': id_, 'alert': False, 'critical': False, 'text': f'{text} Buka admin: {ADMIN}#{page}'}


def _alert(id_: str, name: str, more: str, critical: bool = False) -> dict:
    return {'id': id_, 'alert': True, 'critical': critical, 'name': name, 'text': f'{name}. {more}'}


def _posts(conn) -> list[dict]:
    # Imported here: admin imports this module (as admin_overview does).
    from admin import _POSTS
    return conn.execute(
        'select p.kind, p.id, p.status, (select extract(epoch from min(r.created_at))::bigint '
        'from post_reports r where r.kind = p.kind and r.post_id = p.id) as since '
        f"from ({_POSTS}) p where (p.status = 'approved' and p.reports > 0) "
        "or p.status = 'pending' order by p.created_at, p.id limit 200").fetchall()


def _applications(conn) -> list[dict]:
    return conn.execute("select id, shop_name, area, reach is not null as no_shop "
                        "from partner_applications "
                        "where status = 'new' order by created_at, id limit 200").fetchall()


def _requests(conn) -> list[dict]:
    return conn.execute(
        "select r.id, r.kind, coalesce(p.live->>'name', p.draft->>'name') as name "
        'from partner_requests r join partners p on p.id = r.partner_id '
        "where r.status = 'open' order by r.created_at, r.id limit 200").fetchall()


def _changes(conn) -> list[dict]:
    """Partner shops' pages that wait for the owner. Sent again is new again."""
    return conn.execute(
        "select id, coalesce(live->>'name', draft->>'name') as name, live is not null as live, "
        'extract(epoch from sent_at)::bigint as sent from partners '
        "where sent_at is not null and status <> 'ended' order by sent_at, id limit 200").fetchall()


def _branches(conn, today: date) -> list[dict]:
    """Branches that wait for the owner. Sent again is new again."""
    return [_notice(f"branch:{b['id']}:{int(b['sent_at'].timestamp())}",
                    f"{one_line(r['live']['name'])} hantar "
                    f"{'perubahan cawangan' if b['live'] else 'cawangan baharu di'} "
                    f"{one_line(b['draft']['place'])} untuk disemak.", 'today')
            for r, b in branches.waiting(conn, today)]


def _certificates(conn, today: date) -> dict:
    """SSM certificates: the notices, and how many wait to be checked or have expired."""
    rows = conn.execute("select * from partners where status <> 'ended' order by id").fetchall()
    files = certificates.waiting_of(conn, rows)
    out, late = [], 0
    for r in rows:
        name, file = one_line((r['live'] or r['draft'])['name'] or ''), files.get(r['id'])
        if file:
            out.append((f"cert:{file['id']}", f'{name} hantar sijil SSM untuk disemak.', 'today'))
        elif certificates.known(r) and rules.is_live(r, today):
            late += certificates.late(r, file, today)
            out += [(id_, text, 'shops') for id_, text in _last_check(r, name, today)]
    return {'notices': out, 'waiting': len(files), 'late': late}


def _last_check(r: dict, name: str, today: date) -> list[tuple[str, str]]:
    """What the last check of a live shop's certificate says today."""
    pid, expires, now = r['id'], r['cert_expires_on'], certificates.due(r, today)
    on = expires and f'{expires.day} {MONTHS[expires.month - 1]} {expires.year}'
    if now == 'soon':
        return [(f'cert-soon:{pid}:{expires}', f'Sijil SSM {name} luput pada {on}.')]
    if now == 'asked' and not expires and not r['cert_asked_on']:
        return [(f"cert-again:{pid}:{r['cert_checked_on']}",
                 f'Sijil SSM {name} perlu disemak semula.')]
    if now != 'expired':
        return []
    out = [(f'cert-expired:{pid}:{expires}',
            f'Sijil SSM {name} sudah luput pada {on}. Kad masih dipaparkan.')]
    again = certificates.remind_again_on(r)
    if again <= today:
        out.append((f'cert-late:{pid}:{again}',
                    f'{name} belum hantar sijil SSM baharu. Kad masih dipaparkan.'))
    return out


def _alerts(advisor: dict | None) -> tuple[list[dict], list[str]]:
    """(what is wrong, the alerts nobody can judge now)."""
    if advisor is None:
        return [], [*BALANCE, 'cap-reached']
    out, unknown = [], []
    state = (advisor['balance'] or {}).get('state', 'failing')
    if state == 'failing':
        unknown = list(BALANCE)
    elif state == 'down':
        out.append(_alert('tanya-down', 'Tanya tak berfungsi', 'Semak akaun DeepSeek.', critical=True))
    elif state == 'very_low':
        out.append(_alert('balance-very-low', 'Baki DeepSeek hampir habis',
                          'Tambah baki sebelum Tanya berhenti.'))
    elif state == 'low':
        out.append(_alert('balance-low', 'Baki DeepSeek rendah', 'Tambah baki tak lama lagi.'))
    spend = advisor['spend']
    if spend['cap'] is not None and spend['today'] >= spend['cap']:
        out.append(_alert('cap-reached', 'Had belanja harian Tanya dicapai',
                          'Tanya berhenti sampai 12 tengah malam.'))
    return out, unknown


def current() -> dict:
    at = now()
    today = at.astimezone(MYT).date()
    with db.pool().connection() as conn:
        posts = _panel(conn, 'bot posts', _posts) or []
        shops = _panel(conn, 'bot applications', _applications) or []
        asks = _panel(conn, 'bot requests', _requests) or []
        changes = _panel(conn, 'bot changes', _changes) or []
        places = _panel(conn, 'bot branches', _branches, today) or []
        certs = _panel(conn, 'bot certificates', _certificates, today) or {
            'notices': [], 'waiting': 0, 'late': 0}
        advisor = _panel(conn, 'bot advisor', _advisor, at, today - timedelta(days=6), today)
    reported = [p for p in posts if p['status'] == 'approved']
    hidden = [p for p in posts if p['status'] == 'pending']
    alerts, unknown = _alerts(advisor)
    notices = alerts + [
        _notice(f"hidden:{p['kind']}:{p['id']}:{p['since'] or 0}",
                f"1 {KINDS[p['kind']]} disembunyikan selepas 3 laporan.", 'posts') for p in hidden
    ] + [
        _notice(f"report:{p['kind']}:{p['id']}:{p['since']}",
                f"1 {KINDS[p['kind']]} dilaporkan.", 'today') for p in reported
    ] + [
        _notice(f"application:{a['id']}", 'Kedai baru mohon: '
                f"{one_line(a['shop_name'])}, {one_line(a['area'])}."
                f"{' Tiada kedai fizikal.' if a['no_shop'] else ''}", 'today') for a in shops
    ] + [
        _notice(f"request:{r['id']}", f"{one_line(r['name'] or '')} {ASKS[r['kind']]}.", 'today')
        for r in asks
    ] + [
        _notice(f"change:{c['id']}:{c['sent']}", f"{one_line(c['name'] or '')} hantar "
                f"{'perubahan halaman' if c['live'] else 'halaman baharu'} untuk disemak.", 'today')
        for c in changes
    ] + places + [_notice(*c) for c in certs['notices']]
    waiting = [f'{n} {what}' for n, what in (
        (len(reported), 'post dilaporkan'), (len(hidden), 'post disembunyikan oleh laporan'),
        (len(shops), 'permohonan kedai'), (len(asks), 'permintaan rakan'),
        (len(changes), 'halaman rakan untuk disemak'), (len(places), 'cawangan untuk disemak'),
        (certs['waiting'], 'sijil SSM untuk disemak'),
        (certs['late'], 'sijil SSM sudah luput')) if n]
    return {'generatedAt': at.strftime('%Y-%m-%dT%H:%M:%SZ'), 'notices': notices,
            'unknown': unknown, 'waiting': ', '.join(waiting) or None}
