#!/usr/bin/env python3
"""Bantuan laptop di SiswaSpecs. OpenBot menjalankannya; lihat README.md di sini.

    python3 aid.py list                       senarai kami, apa yang menunggu, apa yang ditolak
    python3 aid.py new FAIL.json              bantuan baharu
    python3 aid.py change ID FAIL.json        fakta yang berubah pada bantuan yang ada
    python3 aid.py check ID same|gone|failed  hasil semakan harian

It can only read our list, send a proposal for the owner to approve, and say how a
daily check went. The key comes from SISWASPECS_AID_KEY or --key-file. Python 3.9 or
later, standard library only.

One failed try does not mean a page is gone: the first is kept in siswaspecs_aid.json
beside this file, and only a second one some hours later turns the button off.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API = 'https://api-production-60dc.up.railway.app/bot-api/aid'
AGAIN_AFTER = timedelta(hours=3)
TOO_LONG_AGO = timedelta(days=3)
# Why a proposal was not kept. None of these is a fault, and none needs another try.
WHY = {'already listed': 'Sudah ada dalam senarai. Kalau faktanya berubah, guna change.',
       'nothing new': 'Tiada apa yang baharu. Guna check same.',
       'rejected before': 'Pemilik sudah menolak yang ini. Hantar semula hanya kalau tarikh atau alamatnya berubah.',
       'hidden': 'Pemilik sudah sorokkan bantuan ini. Jangan hantar lagi.',
       'too many today': 'Cukup untuk hari ini. Sambung esok.',
       'too many waiting': 'Terlalu banyak yang menunggu pemilik. Cuba lagi esok.'}


def now():
    return datetime.now(timezone.utc)


def call(method, path, key, body=None):
    """(status, JSON). Status 0 when there was no usable answer."""
    headers = {'User-Agent': 'siswaspecs-aid/1', 'Accept': 'application/json', 'Authorization': 'Bearer ' + key}
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(API + path, data, headers, method=method),
                                    timeout=25) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except ValueError:
            return e.code, None
    except (OSError, ValueError):
        return 0, None


def explain(status, answer):
    """Why it did not work, in one line for each thing."""
    if status in (401, 403):
        return 'SiswaSpecs menolak kunci ini. Minta pemilik buat kunci baharu di admin, halaman Numbers.'
    if status == 404:
        return 'Tiada bantuan dengan ID itu. Jalankan list semula.'
    detail = (answer or {}).get('detail')
    if status == 422 and isinstance(detail, list):
        return '\n'.join(f"{'.'.join(map(str, e.get('loc', [])[1:]))}: {e.get('msg')}" for e in detail)
    if status == 422 and isinstance(detail, dict):
        return '\n'.join(detail.get('errors') or [str(detail.get('why'))])
    return f'SiswaSpecs tak menjawab ({status}). Cuba lagi kemudian.'


def ask(method, path, key, body=None):
    """The answer, or stop with the reason."""
    status, answer = call(method, path, key, body)
    if status not in (200, 201):
        sys.exit(explain(status, answer))
    return status, answer


def send(key, body):
    status, answer = call('POST', '/proposals', key, body)
    detail = (answer or {}).get('detail')
    if status in (409, 429) and isinstance(detail, dict) and detail.get('why') in WHY:
        extra = f" ID: {detail['id']}" if detail.get('id') else ''
        return WHY[detail['why']] + extra
    if status not in (200, 201):
        sys.exit(explain(status, answer))
    return ('Dihantar. Pemilik akan semak.' if status == 201
            else 'Bantuan ini sudah menunggu pemilik. Yang terbaru disimpan.')


def load(path):
    try:
        with open(path, encoding='utf-8') as f:
            memory = json.load(f)
        return memory if isinstance(memory, dict) else {}
    except (OSError, ValueError):
        return {}


def check(key, aid, result, path):
    memory = load(path)
    if result == 'failed':
        first = memory.get(aid)
        ago = now() - datetime.fromisoformat(first) if first else None
        if ago is not None and AGAIN_AFTER <= ago <= TOO_LONG_AGO:
            result = 'gone'
        else:
            if ago is None or ago > TOO_LONG_AGO:
                memory[aid] = now().isoformat()
                save(path, memory)
            return 'Dicatat. Cuba buka laman itu sekali lagi selepas 3 jam.'
    ask('POST', f'/{aid}/check', key, {'result': result})
    if memory.pop(aid, None):
        save(path, memory)
    return 'Disemak hari ini.' if result == 'same' else 'Butang bantuan ini dimatikan. Pemilik akan diberitahu.'


def save(path, memory):
    with open(path + '.part', 'w', encoding='utf-8') as f:
        json.dump(memory, f)
    os.replace(path + '.part', path)


def read(path):
    try:
        with open(path, encoding='utf-8') as f:
            body = json.load(f)
    except (OSError, ValueError) as e:
        sys.exit(f'Fail itu tidak boleh dibaca sebagai JSON: {e}')
    if not isinstance(body, dict):
        sys.exit('Fail itu mesti satu objek JSON.')
    return body


def main(argv=None):
    here = os.path.dirname(os.path.abspath(__file__))
    args = argparse.ArgumentParser()
    args.add_argument('--key-file', help='file that holds only the key')
    args.add_argument('--state', default=os.path.join(here, 'siswaspecs_aid.json'))
    what = args.add_subparsers(dest='what', required=True)
    what.add_parser('list')
    what.add_parser('new').add_argument('file')
    change = what.add_parser('change')
    change.add_argument('id')
    change.add_argument('file')
    look = what.add_parser('check')
    look.add_argument('id')
    look.add_argument('result', choices=('same', 'gone', 'failed'))
    args = args.parse_args(argv)
    if args.key_file:
        with open(args.key_file, encoding='utf-8') as f:
            key = f.read().strip()
    else:
        key = os.environ.get('SISWASPECS_AID_KEY', '').strip()
    if not key:
        sys.exit('No key: use --key-file, or SISWASPECS_AID_KEY.')
    if args.what == 'list':
        print(json.dumps(ask('GET', '', key)[1], ensure_ascii=False, indent=1))
    elif args.what == 'check':
        print(check(key, args.id, args.result, args.state))
    else:
        body = read(args.file)
        print(send(key, {**body, 'aidId': args.id} if args.what == 'change' else body))


if __name__ == '__main__':
    main()
