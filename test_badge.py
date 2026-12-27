"""The partner badge on a shop's own website. Run through dev/test-local.sh,
never against production."""
import base64
import hashlib
import re
from datetime import date

import psycopg
import pytest

from test_admin import clean, client, close_pool, env, password_hash  # noqa: F401
from test_rakan import CONTENT, clock, fresh, make, owner  # noqa: F401
import main
import rakan_partners as partners


def get(client, **q):
    return client.get('/lencana', params=q)


def empty(r):
    return re.search(r'<body>(.*)</body>', r.text, re.S).group(1).strip() == ''


OFFER = {'ms': 'Potongan RM10', 'en': 'RM10 off', 'code': 'UPTM10'}


def test_card_in_malay_by_default(client, owner):
    pid = make(owner, {**CONTENT, 'offer': OFFER})
    r = get(client, kedai=pid)
    assert r.status_code == 200 and r.headers['content-type'].startswith('text/html')
    for text in ('Kedai rakan', 'Tawaran pelajar', 'Potongan RM10', 'Lihat kami di SiswaSpecs'):
        assert text in r.text
    assert f'href="https://siswaspecs.com/#/explore/shops/{pid}"' in r.text
    assert 'target="_blank"' in r.text and 'rel="noopener"' in r.text


def test_card_in_english(client, owner):
    pid = make(owner, {**CONTENT, 'offer': OFFER})
    text = get(client, kedai=pid, bahasa='en').text
    for part in ('lang="en"', 'Partner shop', 'Student offer', 'RM10 off', 'See us on SiswaSpecs',
                 f'https://siswaspecs.com/en/#/explore/shops/{pid}'):
        assert part in text
    assert 'Potongan' not in text


def test_an_offer_only_in_malay_still_shows_in_english(client, owner):
    pid = make(owner, {**CONTENT, 'offer': {**OFFER, 'en': None}})
    assert 'Potongan RM10' in get(client, kedai=pid, bahasa='en').text


def test_no_offer_and_small_size_leave_the_offer_out(client, owner):
    pid = make(owner, {**CONTENT, 'offer': None})
    r = get(client, kedai=pid)
    assert 'Tawaran' not in r.text and 'Lihat kami' in r.text
    pid = make(owner, {**CONTENT, 'offer': OFFER}, lat=3.2, lon=101.7)
    r = get(client, kedai=pid, saiz='kecil')
    assert 'Kedai rakan' in r.text and 'Tawaran' not in r.text and 'Lihat kami' not in r.text


def test_dark_card(client, owner):
    pid = make(owner)
    assert 'class="gelap"' in get(client, kedai=pid, warna='gelap').text
    assert 'class="gelap"' not in get(client, kedai=pid).text


def test_unknown_choices_fall_back(client, owner):
    pid = make(owner)
    r = get(client, kedai=pid, saiz='<b>', bahasa='xx', warna='pink')
    assert r.status_code == 200 and r.text == get(client, kedai=pid).text


@pytest.mark.parametrize('pid', ['', 'rk-000000000000', "'; drop", '\x00', '<script>', 'x' * 5000])
def test_an_unknown_shop_shows_nothing(client, pid):
    r = get(client, kedai=pid)
    assert r.status_code == 200 and empty(r) and 'href' not in r.text


def test_nothing_without_a_shop(client):
    assert empty(client.get('/lencana'))


def test_nothing_before_publishing_after_ending_or_when_the_time_is_up(client, owner, clock):
    draft = make(owner, publish=False)
    assert empty(get(client, kedai=draft))
    pid = make(owner)
    assert not empty(get(client, kedai=pid))
    day = clock['day']
    clock['day'] = date(2029, 1, 1)
    assert empty(get(client, kedai=pid))
    clock['day'] = day
    assert owner(f'/partners/{pid}/end', {}).status_code == 200
    assert empty(get(client, kedai=pid))


def test_shop_text_is_escaped(client, owner):
    pid = make(owner, {**CONTENT, 'offer': {**OFFER, 'ms': '<img src=x onerror=a()> "&'}})
    text = get(client, kedai=pid).text
    assert '<img' not in text and '&lt;img src=x onerror=a()&gt; &quot;&amp;' in text


def test_only_public_facts(client, owner):
    pid = make(owner)
    text = get(client, kedai=pid).text
    for private in ('Contoh', '019', '6019', '202601012345', 'Jalan', '2026-12-24'):
        assert private not in text


def check_rules(r):
    csp = r.headers['content-security-policy']
    style = re.search(r'<style>(.*?)</style>', r.text, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert f"'sha256-{digest}'" in csp and "default-src 'none'" in csp
    assert 'unsafe' not in csp and 'script-src' not in csp
    # Not even "frame-ancestors *": that blocks a file on a computer and the
    # sandboxed previews of website builders.
    assert 'frame-ancestors' not in csp
    assert 'x-frame-options' not in r.headers and 'set-cookie' not in r.headers
    assert r.headers['x-robots-tag'] == 'noindex' and '<script' not in r.text


def test_it_may_be_shown_anywhere_but_runs_nothing(client, owner):
    pid = make(owner)
    for r in (get(client, kedai=pid), get(client, kedai='no')):
        check_rules(r)
        assert r.headers['cache-control'] == 'public, max-age=300'


def test_nothing_else_may_be_shown_anywhere(client):
    for path in ('/api/partners', '/rakan-api/me', '/admin-api/session'):
        assert 'frame-ancestors' not in client.get(path).headers.get('content-security-policy', '')


@pytest.mark.parametrize('error', [psycopg.OperationalError, psycopg.errors.UndefinedTable, main.PoolTimeout])
def test_a_database_problem_shows_nothing_and_is_not_kept(client, monkeypatch, error):
    def down(pid):
        raise error('x')
    monkeypatch.setattr(partners, 'live_card', down)
    r = get(client, kedai='rk-000000000000')
    assert r.status_code == 503 and empty(r) and r.headers['cache-control'] == 'no-store'
    check_rules(r)


def test_too_many_visits_show_nothing_instead_of_an_error(client):
    limit = int(main.PHOTO_READ_LIMIT.split('/')[0])
    for _ in range(limit):
        assert get(client).status_code == 200
    r = get(client)
    assert r.status_code == 429 and empty(r) and r.headers['cache-control'] == 'no-store'
    assert client.get('/api/partners').status_code == 200
