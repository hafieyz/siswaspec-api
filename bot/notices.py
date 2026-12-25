#!/usr/bin/env python3
"""Notis SiswaSpecs untuk pemilik. OpenBot menjalankannya setiap 15 minit.

    python3 notices.py --key-file FAIL_KUNCI

It prints the messages to send to the owner, or nothing. It only reads from
SiswaSpecs. What was already said is kept in siswaspecs_notices.json beside
this file. Python 3.9 or later, standard library only.

The rules (docs/superpowers/specs/2026-12-25-openbot-notices-design.md):
  * Each thing is said once. When an alert ends: "Sudah pulih".
  * 23:00 to 07:00 only critical messages; the rest at 07:00.
  * From 09:00, once a day, what is still waiting. Nothing waiting, no message.
  * A failure counts from the second time in a row.
"""
import argparse
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API = 'https://api-production-60dc.up.railway.app/bot-api/notices'
PRICES = 'https://siswaspecs.com/data/models.json'
MYT = timezone(timedelta(hours=8))
KEEP_DAYS = 60
BALANCE = ('balance-low', 'balance-very-low')
# As the admin page: a daily job that did not run.
LATE = {'prices-shopee': ('Harga Shopee', 30), 'prices-lazada': ('Harga Lazada', 36)}


def fetch(url, key=None):
    """(status, JSON). Status 0 when there was no usable answer."""
    headers = {'User-Agent': 'siswaspecs-notices/1', 'Accept': 'application/json'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=25) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None
    except (OSError, ValueError):
        return 0, None


def when(value):
    try:
        t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def late_prices(doc, now):
    """(alerts, the price alerts that cannot be judged now)."""
    if not isinstance(doc, dict):
        return [], list(LATE)
    checked = [when(m.get('priceCheckedAt')) for m in doc.get('models') or []
               if isinstance(m, dict) and m.get('shop') == 'shopee']
    newest = {'prices-shopee': max((t for t in checked if t), default=None),
              'prices-lazada': when(doc.get('lazada_generated_at'))}
    alerts, unknown = [], []
    for id_, (name, hours) in LATE.items():
        if newest[id_] is None:
            unknown.append(id_)
        elif now - newest[id_] > timedelta(hours=hours):
            alerts.append({'id': id_, 'alert': True, 'critical': False,
                           'name': name + ' lambat dikemas kini',
                           'text': f'{name} lambat dikemas kini: '
                                   f'{int((now - newest[id_]).total_seconds() // 3600)} jam lalu. '
                                   'Semak GitHub Actions.'})
    return alerts, unknown


def summary(waiting, active):
    lines = []
    if waiting:
        lines.append(f'Masih menunggu: {waiting}. Buka admin: https://siswaspecs.com/admin')
    if active:
        lines.append('Amaran belum selesai: ' + ', '.join(active.values()) + '.')
    return lines


def step(state, now, status, data, prices):
    """One run. Returns the new state and the messages to send now."""
    local = now.astimezone(MYT)
    today = local.date().isoformat()
    quiet = local.hour >= 23 or local.hour < 7
    state = {'sent': dict(state.get('sent', {})), 'active': dict(state.get('active', {})),
             'queue': list(state.get('queue', [])), 'fails': state.get('fails', 0),
             'down': state.get('down', ''), 'refused': state.get('refused', False),
             'summary': state.get('summary', ''), 'started': state.get('started', False)}
    out = []

    def say(text, critical=False, id_=None):
        if critical or not quiet:
            out.append(text)
        else:
            state['queue'].append({'id': id_, 'text': text})

    if status == 429:
        return state, out
    if status in (401, 403):
        if not state['refused']:
            state['refused'] = True
            say('SiswaSpecs menolak kunci OpenBot. Buat kunci baru di admin, halaman Numbers.')
    elif status != 200 or not isinstance(data, dict) or 'notices' not in data:
        state['fails'] += 1
        if state['fails'] == 2:
            state['down'] = 'Database SiswaSpecs' if status == 503 else 'API SiswaSpecs'
            say(state['down'] + ' tak menjawab.', critical=True)
    ok = status == 200 and isinstance(data, dict) and 'notices' in data
    if ok:
        if state['down']:
            say(f"Sudah pulih: {state['down']} menjawab semula.", critical=True)
        state.update(fails=0, down='', refused=False)

    late, unknown = late_prices(prices, now)
    notices = (data['notices'] if ok else []) + late
    if not ok:  # nothing is known about anything but the prices
        unknown = unknown + [i for i in state['active'] if i not in LATE]
    else:
        unknown = unknown + list(data.get('unknown') or [])
    ids = {n['id'] for n in notices}
    start = ok and not state['started']

    # Alerts that ended.
    for id_, name in list(state['active'].items()):
        if id_ in ids or id_ in unknown:
            continue
        del state['active'][id_]
        state['sent'].pop(id_, None)
        unsaid = [q for q in state['queue'] if q['id'] == id_]
        state['queue'] = [q for q in state['queue'] if q['id'] != id_]
        # Low became very low, or ran out: that is not a recovery.
        worse = id_ in BALANCE and ids & {*BALANCE, 'tanya-down'}
        if not unsaid and not worse:
            say('Sudah pulih: ' + name + '.', critical=id_ == 'tanya-down')

    # What waited for the morning, unless it was dealt with in the night.
    if not quiet and state['queue']:
        out.extend(q['text'] for q in state['queue']
                   if q['id'] is None or q['id'] in ids or not ok and q['id'] not in LATE)
        state['queue'] = []

    # What is new.
    for n in notices:
        if n['alert']:
            state['active'][n['id']] = n['name']
        if n['id'] not in state['sent'] and not start:
            say(n['text'], critical=n['critical'], id_=n['id'])
        if state['started'] or start or n['id'] in LATE:
            state['sent'][n['id']] = today
    old = (local.date() - timedelta(days=KEEP_DAYS)).isoformat()
    state['sent'] = {i: day for i, day in state['sent'].items() if day >= old}

    if start:
        state.update(started=True, summary=today)
        out = ['OpenBot sudah bersambung dengan SiswaSpecs.'] + summary(data.get('waiting'), state['active'])
    elif ok and 9 <= local.hour < 23 and state['summary'] != today:
        state['summary'] = today
        out.extend(summary(data.get('waiting'), state['active']))
    return state, out


def load(path):
    try:
        with open(path, encoding='utf-8') as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save(path, state):
    fd, part = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)))
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(part, path)


def main(argv=None):
    args = argparse.ArgumentParser()
    args.add_argument('--key-file', help='file that holds only the key')
    args.add_argument('--state', default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'siswaspecs_notices.json'))
    args = args.parse_args(argv)
    if args.key_file:
        with open(args.key_file, encoding='utf-8') as f:
            key = f.read().strip()
    else:
        key = os.environ.get('SISWASPECS_BOT_KEY', '').strip()
    if not key:
        sys.exit('No key: use --key-file, or SISWASPECS_BOT_KEY.')
    status, data = fetch(API, key)
    _, prices = fetch(PRICES)
    state, out = step(load(args.state), datetime.now(timezone.utc), status, data, prices)
    save(args.state, state)  # first, so a full disk cannot send the same things for ever
    if out:
        print('\n'.join(out))


if __name__ == '__main__':
    main()
