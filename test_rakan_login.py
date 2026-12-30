"""Rakan part B: the shop's login, own page, waiting changes and requests.
Run through dev/test-local.sh, never against production."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import H, clean, client, close_pool, env, password_hash  # noqa: F401
from test_photos import bucket_env, jpeg, run, store  # noqa: F401
from test_rakan import CONTENT, DETAILS, cards, clock, fresh, make, one, owner  # noqa: F401
from test_rakan_rules import FORM
import main
import rakan_api
import rakan_login as login
import rakan_partners as partners
import rakan_requests as requests
import rakan_rules as rules

R = {'X-Rakan': '1', 'Origin': 'https://siswaspecs.com'}
PASSWORD = 'kedai-contoh-1'
OFFER = CONTENT['offer']


@pytest.fixture(autouse=True)
def fresh_login():
    def wipe():
        login._tries.clear()
        requests._forgot.clear()
    wipe()
    yield
    wipe()


class Browser:
    """One shop's phone, with its own cookies."""
    def __init__(self):
        self.http = TestClient(main.app, base_url='https://testserver')

    def post(self, path, body=None, headers=R, **kw):
        if body is not None or not kw:
            kw['json'] = body if body is not None else {}
        return self.http.post('/rakan-api' + path, headers=headers, **kw)

    def me(self):
        return self.http.get('/rakan-api/me')

    def page(self):
        r = self.me()
        assert r.status_code == 200, r.text
        return r.json()

    def draft(self, changes, send=True, rev=None):
        return self.post('/draft', {'rev': rev or self.page()['rev'], 'changes': changes, 'send': send})


def link(owner, pid):
    r = owner(f'/partners/{pid}/link', {})
    assert r.status_code == 201, r.text
    return r.json()['code']


def join(owner, pid, password=PASSWORD):
    b = Browser()
    r = b.post('/password', {'code': link(owner, pid), 'password': password})
    assert r.status_code == 200, r.text
    return b


def log_in(phone='019-999 9999', password=PASSWORD):
    b = Browser()
    return b, b.post('/login', {'phone': phone, 'password': password})


def open_requests(owner):
    return owner('/requests').json()


# -------------------------------------------------------------- link, login ---
def test_link_sets_a_password_once(owner):
    pid = make(owner)
    code = link(owner, pid)
    b = Browser()
    r = b.post('/link', {'code': code})
    assert r.json() == {'shopName': 'Kedai Komputer Contoh', 'phone': '60199999999', 'first': True}
    assert b.me().status_code == 401  # looking is not logging in
    assert b.post('/password', {'code': code, 'password': 'pendek'}).status_code == 422
    r = b.post('/password', {'code': code, 'password': PASSWORD})
    cookie = r.headers['set-cookie']
    assert all(x in cookie for x in ('__Host-ss_rakan=', 'HttpOnly', 'Secure', 'SameSite=strict',
                                     'Max-Age=2592000'))
    assert b.page()['state'] == 'live'
    assert Browser().post('/password', {'code': code, 'password': PASSWORD}).status_code == 410
    assert log_in()[1].status_code == 200
    assert one(owner, pid)['hasPassword'] is True


def test_two_people_with_one_link(owner):
    code = link(owner, make(owner))
    with ThreadPoolExecutor(2) as pool:
        got = list(pool.map(lambda i: Browser().post(
            '/password', {'code': code, 'password': f'{PASSWORD}{i}'}).status_code, range(2)))
    assert sorted(got) == [200, 410]


def test_replaced_and_expired_links_are_dead(owner):
    pid = make(owner)
    old, new = link(owner, pid), link(owner, pid)
    assert Browser().post('/link', {'code': old}).status_code == 410
    assert Browser().post('/link', {'code': new}).status_code == 200
    run("update partner_links set expires_at = now() - interval '1 second'")
    assert Browser().post('/link', {'code': new}).status_code == 410
    assert Browser().post('/password', {'code': new, 'password': PASSWORD}).status_code == 410


def test_new_password_ends_other_logins(owner):
    pid = make(owner)
    old = join(owner, pid)
    code = link(owner, pid)
    assert old.me().status_code == 200 and log_in()[1].status_code == 200  # a link alone does nothing
    fresh_one = Browser()
    fresh_one.post('/password', {'code': code, 'password': 'kedai-contoh-2'})
    assert old.me().status_code == 401 and fresh_one.me().status_code == 200
    assert log_in()[1].status_code == 401 and log_in(password='kedai-contoh-2')[1].status_code == 200


def test_wrong_number_and_wrong_password_look_the_same(owner):
    join(owner, make(owner))
    a, b, c = (log_in(password='salah-salah')[1], log_in(phone='012-000 0000')[1],
               log_in(phone='bukan nombor')[1])
    assert {x.status_code for x in (a, b, c)} == {401} and a.json() == b.json() == c.json()


def test_five_wrong_pause_that_number_only(owner, monkeypatch):
    main.limiter.reset()
    monkeypatch.setenv('SISWASPEC_RAKAN_LOGIN_LIMIT', '100/minute')
    t = {'now': 1000.0}
    monkeypatch.setattr(login, 'now', lambda: t['now'])
    join(owner, make(owner))
    other = make(owner, contactPhone='012-222 2222', publish=False)
    join(owner, other)
    for phone in ('019-999 9999', '012-000 0000'):  # known and unknown alike
        assert [log_in(phone, 'salah-salah')[1].status_code for _ in range(5)] == [401] * 5
        r = log_in(phone)[1]
        assert (r.status_code, r.json()['detail']) == (429, 'paused')
    assert log_in('012-222 2222')[1].status_code == 200
    t['now'] += login.PAUSE_SECONDS + 1
    assert log_in()[1].status_code == 200


def test_login_limit_per_visitor(owner):
    codes = [log_in(phone=f'012-000 00{i:02}')[1].status_code for i in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429] * 2


def test_logout_and_logout_everywhere(owner):
    pid = make(owner)
    a = join(owner, pid)
    b = log_in()[0]
    assert a.post('/logout').status_code == 204
    assert a.me().status_code == 401 and b.me().status_code == 200
    assert owner(f'/partners/{pid}/logout', {}).status_code == 200
    assert b.me().status_code == 401
    assert log_in()[1].status_code == 200  # the password still works


def test_expired_session(owner):
    b = join(owner, make(owner))
    run("update partner_sessions set expires_at = now() - interval '1 second'")
    assert b.me().status_code == 401


def test_nothing_secret_is_stored_or_shown(owner):
    pid = make(owner)
    code = link(owner, pid)
    b = Browser()
    b.post('/password', {'code': code, 'password': PASSWORD})
    code2 = link(owner, pid)
    token = b.http.cookies.get('__Host-ss_rakan')
    stored = str([run(f'select * from {t}') for t in
                  ('partners', 'partner_links', 'partner_sessions', 'admin_log')])
    assert not any(x in stored for x in (code, code2, token, PASSWORD))
    seen = b.me().text
    assert 'nota rahsia' not in seen and 'scrypt' not in seen and '202601012345' not in seen
    assert 'scrypt' not in owner('/partners').text
    public = owner.client.get('/api/partners').text
    assert not any(x in public for x in ('scrypt', 'nota rahsia', '60199999999', 'sentAt', 'reject'))


def test_two_branches_cannot_share_a_number(owner):
    first, second = make(owner), make(owner, publish=False)
    join(owner, first)
    r = owner(f'/partners/{second}/link', {})
    assert (r.status_code, r.json()['detail']) == (409, 'number in use')
    owner(f'/partners/{first}/end', {})
    join(owner, second, 'kedai-contoh-2')
    # The current shop has the number now; the ended one can't take it back.
    assert log_in()[1].status_code == 401
    assert log_in(password='kedai-contoh-2')[0].page()['state'] == 'draft'
    r = owner(f'/partners/{first}/publish', {'rev': one(owner, first)['rev']})
    assert (r.status_code, r.json()['detail']) == (409, 'number in use')


def test_changing_the_number_kills_the_old_link(owner):
    pid = make(owner)
    code = link(owner, pid)
    assert owner(f'/partners/{pid}/details', {**DETAILS, 'contactPhone': '012-222 2222'}).status_code == 200
    assert Browser().post('/link', {'code': code}).status_code == 410


# -------------------------------------------------------------- who may what ---
POSTS = {'/hours': {'hours': 'Mo-Su 09:00-18:00'}, '/phone': {'phone': None},
         '/closed-today': {'closed': True}, '/closing': {'first': None, 'last': None},
         '/prices-right': {}, '/draft': {'rev': 1, 'changes': {}, 'send': False},
         '/discard': {'rev': 1}, '/requests': {'kind': 'continue'}, '/notices/seen': {'ids': [1]}}
A_BRANCH = {'place': 'Kajang', 'address': 'A', 'lat': 2.99, 'lon': 101.79, 'hours': 'Mo-Su 09:00-18:00'}
POSTS |= {'/branches': {'branch': A_BRANCH, 'same': True}, '/branches/{bid}': {'rev': 1, 'branch': A_BRANCH},
          '/branches/{bid}/discard': {'rev': 1}, '/branches/{bid}/closed-today': {'closed': True},
          '/branches/{bid}/closing': {'first': None, 'last': None}, '/branches/{bid}/remove': {}}


def test_every_route_needs_a_login_and_the_site(owner):
    b = join(owner, make(owner))
    # A new route must be added to POSTS, or here with a reason. The uploads are in main.py.
    assert {r.path.removeprefix('/rakan-api') for r in rakan_api.router.routes} == {
        *POSTS, '/me', '/notices', '/login', '/logout', '/link', '/password', '/forgot'}
    for path, body in POSTS.items():
        assert Browser().post(path, body).status_code == 401, path
        for bad in ({}, {'X-Rakan': '1'}, {**R, 'Origin': 'https://evil.example'},
                    {'Origin': R['Origin']}):
            assert b.post(path, body, headers=bad).status_code == 403, path
    assert Browser().post('/photos?label=front', content=jpeg(400, 300)).status_code == 401
    assert b.post('/photos?label=front', headers={}, content=b'x').status_code == 403
    assert Browser().post('/branch-photos', content=jpeg(400, 300)).status_code == 401
    assert b.post('/branch-photos', headers={}, content=b'x').status_code == 403
    for path in ('/login', '/link', '/password', '/forgot'):
        assert b.post(path, {}, headers={}).status_code == 403, path
    assert b.me().headers['cache-control'] == 'no-store'


def test_shop_and_owner_logins_open_nothing_of_each_other(owner):
    pid = make(owner)
    b = join(owner, pid)
    for path in ('/partners', '/requests', '/applications', '/session'):
        assert b.http.get('/admin-api' + path, headers=H).status_code == 401
    assert owner.client.get('/rakan-api/me').status_code == 401
    b.http.cookies.set('__Host-ss_admin', b.http.cookies.get('__Host-ss_rakan'))
    assert b.http.get('/admin-api/partners', headers=H).status_code == 401


def test_shop_a_cannot_touch_shop_b(owner, store):
    a_id = make(owner)
    b_id = make(owner, contactPhone='012-222 2222', address='Rahsia B')
    a, b = join(owner, a_id), join(owner, b_id, 'kedai-contoh-2')
    photo = b.post('/photos?label=front', content=jpeg(400, 300)).json()['id']
    before = one(owner, b_id)
    # An id sent along is refused or ignored; a photo of B's is not A's to use.
    for path, body in POSTS.items():
        a.post(path, {**body, 'id': b_id, 'partnerId': b_id, 'pid': b_id})
    r = a.draft({'photos': [{'id': photo, 'label': 'front'}]}, send=False)
    assert (r.status_code, r.json()['detail']) == (422, 'unknown photo')
    after = one(owner, b_id)
    for x in (before, after):
        x.pop('photoUrls')
    assert after == before
    text = a.me().text
    assert 'Rahsia B' not in text and photo not in text and b_id not in text


def test_owner_only_parts_are_refused(owner):
    b = join(owner, make(owner))
    for extra in ({'place': 'X'}, {'whatsapp': '012-222 2222'}, {'hours': 'Mo-Su 09:00-18:00'},
                  {'pricesOn': '2026-12-24'}, {'lat': 1}):
        assert b.draft(extra).status_code == 422, extra


# ------------------------------------------------------------------ at once ---
def test_hours_and_phone_go_live_at_once(owner, client):
    pid = make(owner)
    b = join(owner, pid)
    assert b.post('/hours', {'hours': 'Mo-Su 09:00-18:00'}).status_code == 200
    assert b.post('/phone', {'phone': '03-9200 0000'}).status_code == 200
    card = cards(client)[0]
    assert (card['hours'], card['phone']) == ('Mo-Su 09:00-18:00', '60392000000')
    assert one(owner, pid)['changed'] is False
    assert b.post('/phone', {'phone': None}).status_code == 200 and cards(client)[0]['phone'] is None
    assert b.post('/hours', {'hours': 'bila-bila'}).status_code == 422
    assert b.post('/hours', {'hours': None}).status_code == 422


def test_hours_do_not_publish_the_rest_of_the_draft(owner, client):
    b = join(owner, make(owner))
    draft = b.page()['draft']
    assert b.draft({'name': 'Nama Baharu'}, send=False).status_code == 200
    b.post('/hours', {'hours': 'Mo-Su 09:00-18:00'})
    card, page = cards(client)[0], b.page()
    assert card['name'] == draft['name'] and card['hours'] == 'Mo-Su 09:00-18:00'
    assert page['draft']['name'] == 'Nama Baharu'


def test_closed_today_clears_at_malaysian_midnight(owner, client, clock):
    b = join(owner, make(owner))
    assert cards(client)[0]['closedUntil'] is None
    b.post('/closed-today', {'closed': True})
    assert cards(client)[0]['closedUntil'] == '2027-01-10' and b.page()['closedToday']
    clock['day'] += timedelta(days=1)
    assert cards(client)[0]['closedUntil'] is None and not b.page()['closedToday']


def test_today_is_malaysian(monkeypatch):
    from datetime import datetime, timezone
    late = datetime(2027, 1, 9, 16, 0, tzinfo=timezone.utc)  # 00:00 on the 10th in Malaysia
    monkeypatch.setattr(rules, 'now', lambda: late.astimezone(rules.MYT))
    assert rules.today().isoformat() == '2027-01-10'


def test_closing_dates(owner, client, clock):
    b = join(owner, make(owner))
    for first, last in (('2027-01-09', '2027-01-09'), ('2027-01-15', '2027-01-12'),
                        ('2027-01-12', '2027-12-12'), ('2027-01-12', None)):
        assert b.post('/closing', {'first': first, 'last': last}).status_code == 422
    assert b.post('/closing', {'first': '2027-01-12', 'last': '2027-01-14'}).status_code == 200
    b.post('/closed-today', {'closed': True})
    assert b.post('/closed-today', {'closed': False}).status_code == 200  # the later dates stay
    got = {}
    for day in range(10, 16):
        clock['day'] = clock['day'].replace(day=day)
        got[day] = cards(client)[0]['closedUntil']
    assert got == {10: None, 11: None, 12: '2027-01-14', 13: '2027-01-14', 14: '2027-01-14', 15: None}
    clock['day'] = clock['day'].replace(day=13)
    b.post('/closed-today', {'closed': False})  # Buka semula in the middle of it
    assert cards(client)[0]['closedUntil'] is None and b.page()['closedTo'] is None


# --------------------------------------------------------------- after check ---
@pytest.fixture
def shop(owner, store):
    """A live shop with a photo, logged in."""
    pid = make(owner)
    b = join(owner, pid)
    photo = b.post('/photos?label=front', content=jpeg(400, 300)).json()['id']
    assert owner(f'/partners/{pid}/publish', {'rev': one(owner, pid)['rev']}).status_code == 200
    b.pid, b.photo = pid, photo
    return b


NEW = [{'key': 'windows', 'priceRm': 60}, {'key': 'ram'}]


def test_nothing_waiting_is_public(shop, owner, client):
    before = cards(client)
    second = shop.post('/photos?label=counter', content=jpeg(400, 300)).json()['id']
    r = shop.draft({'name': 'Nama Baharu', 'services': NEW,
                    'offer': {'ms': 'Tawaran baharu', 'code': 'BARU20'},
                    'photos': [{'id': second, 'label': 'counter'}, {'id': shop.photo, 'label': 'front'}]})
    assert r.status_code == 200, r.text
    assert cards(client) == before
    assert client.get(f'/api/partners/{shop.pid}/photo/{second}').status_code == 404
    p = one(owner, shop.pid)
    assert p['sentAt'].endswith('Z') and p['changed'] and p['live']['name'] == before[0]['name']
    assert shop.page()['card']['name'] == before[0]['name']
    assert owner('/overview').json()['rakan']['changes'] == 1

    assert owner(f'/partners/{shop.pid}/publish', {'rev': p['rev']}).status_code == 200
    card = cards(client)[0]
    assert card['name'] == 'Nama Baharu' and card['services'][0]['priceRm'] == 60
    assert card['pricesOn'] == rules.today().isoformat() and card['photos'][0]['id'] == second
    page = shop.page()
    assert page['sentAt'] is None and page['draft'] == page['live']


def test_owner_approves_only_what_they_looked_at(shop, owner, client):
    shop.draft({'services': NEW})
    seen = one(owner, shop.pid)['rev']
    shop.draft({'services': [{'key': 'windows', 'priceRm': 999}]})
    r = owner(f'/partners/{shop.pid}/publish', {'rev': seen})
    assert (r.status_code, r.json()['detail']) == (409, 'stale')
    assert cards(client)[0]['services'][0]['priceRm'] == 50


def test_reject_undo_and_send_again(shop, owner, client):
    before = cards(client)
    path = f'/partners/{shop.pid}/reject'
    assert owner(path, {'rev': one(owner, shop.pid)['rev'], 'reason': 'x'}).status_code == 404  # none sent
    shop.draft({'services': NEW})
    rev = one(owner, shop.pid)['rev']
    assert owner(path, {'rev': rev - 1, 'reason': 'Lama'}).status_code == 409
    assert owner(path, {'rev': rev, 'reason': '  '}).status_code == 422
    assert owner(path, {'rev': rev, 'reason': 'Harga tersilap?'}).status_code == 200
    page = shop.page()
    assert page['rejectReason'] == 'Harga tersilap?' and page['sentAt'] is None
    assert page['draft']['services'][0]['priceRm'] == 60 and cards(client) == before
    assert owner(path, {'rev': rev, 'reason': None}).status_code == 200  # undo
    page = shop.page()
    assert page['rejectReason'] is None and page['sentAt']
    owner(path, {'rev': rev, 'reason': 'Tetap salah'})
    assert shop.draft({'services': [{'key': 'windows', 'priceRm': 55}]}).status_code == 200
    assert shop.page()['rejectReason'] is None and one(owner, shop.pid)['sentAt']


def test_discard_goes_back_to_live(shop, owner, client, store):
    second = shop.post('/photos?label=counter', content=jpeg(400, 300)).json()['id']
    shop.draft({'services': NEW})
    assert shop.post('/discard', {'rev': 1}).status_code == 409
    assert shop.post('/discard', {'rev': shop.page()['rev']}).status_code == 200
    page = shop.page()
    assert page['draft'] == page['live'] and page['sentAt'] is None
    assert run('select id from partner_photos') == [{'id': shop.photo}]
    assert client.get(f'/api/partners/{shop.pid}/photo/{second}').status_code == 404


def test_sending_needs_something_new_and_the_latest(shop):
    r = shop.draft({})
    assert (r.status_code, r.json()['detail']) == (409, 'nothing new')
    r = shop.draft({'name': 'Lain'}, rev=1)
    assert (r.status_code, r.json()['detail']) == (409, 'stale')
    r = shop.draft({'photos': []})
    assert (r.status_code, r.json()['detail']) == (422, {'missing': ['photos']})
    r = shop.draft({'services': [{'key': 'ssd'}, {'key': 'ssd'}]})
    assert r.status_code == 422


def test_new_shop_fills_in_its_page(owner, client, store):
    pid = make(owner, content=None, publish=False)
    b = join(owner, pid)
    page = b.page()
    assert page['state'] == 'draft' and page['card'] is None
    assert set(page['missing']) == {'name', 'place', 'hours', 'services', 'photos'}
    # The area is the owner's; a shop from an application already has it.
    owner(f'/partners/{pid}/draft', {'rev': 1, 'content': {**CONTENT, 'name': None, 'hours': None,
                                                          'services': [], 'offer': None, 'pricesOn': None}})
    assert b.draft({'name': 'Kedai B'}, send=False).status_code == 200
    r = b.draft({}, send=True)
    assert r.status_code == 422 and set(r.json()['detail']['missing']) == {
        'hours', 'services', 'photos'}
    b.post('/hours', {'hours': 'Mo-Su 09:00-18:00'})
    b.post('/photos?label=front', content=jpeg(400, 300))
    # An offer for students is the shop's choice, not a condition.
    assert b.draft({'services': NEW}, send=True).status_code == 200
    assert cards(client) == []
    assert owner(f'/partners/{pid}/publish', {'rev': one(owner, pid)['rev']}).status_code == 200
    assert cards(client)[0]['name'] == 'Kedai B' and b.page()['state'] == 'live'
    assert cards(client)[0]['offer'] is None
    # It can add one later, and take it off again.
    for offer in (OFFER, None):
        assert b.draft({'offer': offer}, send=True).status_code == 200
        assert owner(f'/partners/{pid}/publish', {'rev': one(owner, pid)['rev']}).status_code == 200
        assert (cards(client)[0]['offer'] or {}).get('code') == (offer or {}).get('code')


def test_photo_limits(shop):
    for _ in range(4):
        assert shop.post('/photos?label=other', content=jpeg(400, 300)).status_code == 201
    assert shop.post('/photos?label=other', content=jpeg(400, 300)).json()['detail'] == 'too many photos'
    assert shop.post('/photos?label=other', content=b'not a photo').status_code == 422


def test_prices_question(shop, owner, client, clock):
    assert shop.page()['askPrices'] is False
    clock['day'] = rules.add_months(clock['day'], 2) + timedelta(days=20)  # 2027-03-30
    owner(f'/partners/{shop.pid}/term', {'plan': 'trial', 'endsOn': '2027-12-31'})
    assert shop.page()['askPrices'] is True
    shop.draft({'services': NEW})
    assert shop.page()['askPrices'] is False
    r = shop.post('/prices-right')
    assert (r.status_code, r.json()['detail']) == (409, 'prices waiting')
    shop.post('/discard', {'rev': shop.page()['rev']})
    assert shop.post('/prices-right').status_code == 200
    assert cards(client)[0]['pricesOn'] == '2027-03-30' and shop.page()['askPrices'] is False


def test_putting_a_price_back_keeps_its_date(shop):
    live = shop.page()['live']
    shop.draft({'services': NEW}, send=False)
    assert shop.page()['draft']['pricesOn'] == rules.today().isoformat()
    shop.draft({'services': live['services']}, send=False)
    assert shop.page()['draft'] == live


# -------------------------------------------------------------------- links ---
LINKS = {'website': 'https://kedaicontoh.com.my', 'instagram': 'kedaicontoh', 'threads': 'kedaicontoh'}


def approve(owner, shop):
    assert owner(f'/partners/{shop.pid}/publish', {'rev': one(owner, shop.pid)['rev']}).status_code == 200


def test_links_wait_for_the_owner(shop, owner, client):
    assert not cards(client)[0]['links']
    assert shop.draft({'links': LINKS}).status_code == 200
    p = one(owner, shop.pid)
    assert p['sentAt'] and p['changed'] and p['draft']['links'] == LINKS and not cards(client)[0]['links']
    approve(owner, shop)
    assert cards(client)[0]['links'] == LINKS and shop.page()['sentAt'] is None
    # A changed one: students keep the old one until it is checked.
    shop.draft({'links': {**LINKS, 'instagram': 'kedai.baharu'}})
    assert cards(client)[0]['links'] == LINKS and shop.page()['sentAt']


def test_an_emptied_link_leaves_the_card_at_once(shop, owner, client):
    shop.draft({'links': LINKS})
    approve(owner, shop)
    seen = one(owner, shop.pid)['rev']
    assert shop.draft({'links': {'instagram': 'kedaicontoh', 'threads': None}}, send=False).status_code == 200
    assert cards(client)[0]['links'] == {'instagram': 'kedaicontoh'}
    page = shop.page()
    assert page['draft'] == page['live'] and page['sentAt'] is None and page['rev'] > seen
    # With a new one next to it: only the new one waits.
    assert shop.draft({'links': {'tiktok': 'kedaicontoh'}}).status_code == 200
    assert not cards(client)[0]['links'] and shop.page()['sentAt']
    approve(owner, shop)
    assert cards(client)[0]['links'] == {'tiktok': 'kedaicontoh'}
    # Also when the page asks to send it: gone, and nothing waits.
    assert shop.draft({'links': {}}, send=True).status_code == 200
    assert not cards(client)[0]['links'] and shop.page()['sentAt'] is None
    assert shop.draft({'links': {}}).json()['detail'] == 'nothing new'


def test_an_emptied_link_does_not_send_or_answer_anything_else(shop, owner, client):
    shop.draft({'links': LINKS})
    approve(owner, shop)
    shop.draft({'name': 'Nama Baharu'}, send=False)
    shop.draft({'links': {}}, send=False)
    page = shop.page()
    assert page['sentAt'] is None and page['draft']['name'] == 'Nama Baharu' != page['live']['name']
    shop.draft({'name': 'Nama Baharu', 'links': LINKS})
    shop.draft({'links': {}}, send=False)
    assert shop.page()['sentAt']  # the name still waits
    owner(f'/partners/{shop.pid}/reject', {'rev': one(owner, shop.pid)['rev'], 'reason': 'Nama lain.'})
    shop.draft({'links': {}}, send=False)
    assert shop.page()['rejectReason'] == 'Nama lain.'


def test_taking_back_a_link_that_waits(shop, owner):
    shop.draft({'links': LINKS})
    assert shop.draft({'links': {}}, send=False).status_code == 200
    page = shop.page()
    assert page['sentAt'] is None and page['draft'] == page['live']
    assert owner('/overview').json()['rakan']['changes'] == 0


def test_other_parts_leave_the_links_alone(shop, owner, client):
    shop.draft({'links': LINKS})
    approve(owner, shop)
    p = one(owner, shop.pid)
    # The owner takes one off in the card form; that waits for Publish.
    owner(f'/partners/{shop.pid}/draft', {'rev': p['rev'], 'content': {**p['draft'], 'links': {'website': LINKS['website']}}})
    shop.draft({'name': 'Nama Baharu'})
    assert cards(client)[0]['links'] == LINKS
    approve(owner, shop)
    assert cards(client)[0]['links'] == {'website': LINKS['website']}


def test_a_card_from_before_links_is_not_changed(shop, owner):
    run("update partners set live = live - 'links', draft = draft - 'links'")
    p = one(owner, shop.pid)
    owner(f'/partners/{shop.pid}/draft', {'rev': p['rev'], 'content': p['draft']})
    assert one(owner, shop.pid)['changed'] is False
    assert shop.draft({'links': {}}).json()['detail'] == 'nothing new'


def test_a_new_shop_saves_links_without_sending(owner, client, store):
    pid = make(owner, content=None, publish=False)
    b = join(owner, pid)
    assert 'links' not in b.page()['draft']  # like every card without any
    assert b.draft({'links': LINKS}, send=False).status_code == 200
    page = b.page()
    assert page['draft']['links'] == LINKS and page['sentAt'] is None and 'links' not in page['missing']


# ------------------------------------------------------------ end, own totals ---
def test_an_ended_shop_looks_but_does_not_edit(shop, owner):
    shop.draft({'services': NEW})
    owner(f'/partners/{shop.pid}/end', {})
    page = shop.page()
    assert (page['state'], page['canEdit'], page['sentAt']) == ('ended', False, None)
    for path, body in POSTS.items():
        want = {'/requests': 202, '/notices/seen': 204}.get(path, 409)  # it still has the bell
        r = shop.post(path, body)
        assert r.status_code == want, path
    assert shop.draft({'name': 'X'}).json()['detail'] == 'ended'
    assert shop.post('/photos?label=other', content=jpeg(400, 300)).status_code == 409
    assert shop.post('/requests', {'kind': 'number', 'phone': '012-222 2222'}).status_code == 409
    assert [r['kind'] for r in open_requests(owner)] == ['continue']
    assert log_in()[1].status_code == 200


def test_a_shop_past_its_date_cannot_edit(shop, clock):
    clock['day'] = rules.add_months(clock['day'], 6)
    assert shop.page()['state'] == 'stopped' and shop.page()['canEdit'] is False
    assert shop.post('/hours', {'hours': 'Mo-Su 09:00-18:00'}).status_code == 409


def test_totals_are_the_shops_own(owner):
    day = rules.today()
    old = make(owner, shopId='kedai-contoh')
    a = join(owner, old)
    run("update partners set created_at = now() - interval '200 days'")
    run('insert into shop_taps (day, shop_id, kind, count) values (%s, %s, %s, 7), (%s, %s, %s, 9)',
        day, 'kedai-contoh', 'open', day, 'kedai-lain', 'open')
    assert a.page()['taps']['thisMonth'] == {'open': 7, 'code': 0, 'whatsapp': 0, 'directions': 0, 'phone': 0,
                                             'website': 0, 'social': 0}
    # The listing passes to another partner: neither sees the other's days.
    owner(f'/partners/{old}/end', {})
    run('update partners set ended_on = %s where id = %s', day - timedelta(days=1), old)
    new = make(owner, shopId='kedai-contoh', contactPhone='012-222 2222')
    b = join(owner, new, 'kedai-contoh-2')
    assert a.page()['taps']['thisMonth']['open'] == 0
    assert b.page()['taps']['thisMonth']['open'] == 7
    run("update shop_taps set day = day - 1 where shop_id = 'kedai-contoh'")
    assert sum(b.page()['taps'][m]['open'] for m in ('thisMonth', 'lastMonth')) == 0


# ----------------------------------------------------------------- requests ---
def test_forgot_says_the_same_and_changes_nothing(owner):
    pid = make(owner)
    b = join(owner, pid)
    known = Browser().post('/forgot', {'phone': '019-999 9999'})
    unknown = Browser().post('/forgot', {'phone': '012-000 0000'})
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json()) == (
        202, {'accepted': True})
    assert b.me().status_code == 200 and log_in()[1].status_code == 200
    got = open_requests(owner)
    assert [(r['kind'], r['partnerId'], r['contactPhone']) for r in got] == [
        ('password', pid, '60199999999')]
    assert owner('/overview').json()['rakan']['requests'] == 1
    Browser().post('/forgot', {'phone': '0199999999'})
    assert len(open_requests(owner)) == 1
    link(owner, pid)
    assert open_requests(owner) == []


def test_forgot_is_limited_per_number(owner, monkeypatch):
    monkeypatch.setenv('SISWASPEC_RAKAN_FORGOT_LIMIT', '100/minute')
    make(owner)
    for i in range(5):
        assert Browser().post('/forgot', {'phone': '019-999 9999'}).status_code == 202
        for r in open_requests(owner):
            owner(f'/requests/{r["id"]}', {'status': 'dismissed'})
    assert len(run('select 1 from partner_requests')) == requests.FORGOT_A_DAY


def test_forgot_limit_per_visitor():
    assert [Browser().post('/forgot', {'phone': '012-000 0000'}).status_code
            for _ in range(4)] == [202, 202, 202, 429]


def test_number_request(owner, client):
    make_content = {**CONTENT, 'whatsapp': '019-999 9999'}
    pid = make(owner, content=make_content)
    b = join(owner, pid)
    assert b.post('/requests', {'kind': 'number'}).status_code == 422
    assert b.post('/requests', {'kind': 'number', 'phone': '011-2345 6789'}).status_code == 202
    assert b.post('/requests', {'kind': 'number', 'phone': '012-222 2222'}).status_code == 202  # ignored
    assert b.page()['requests'] == ['number'] and b.page()['loginPhone'] == '60199999999'
    r = open_requests(owner)[0]
    assert (r['value'], r['contactPhone']) == ('601123456789', '60199999999')
    # Dismiss changes nothing and can be undone; done changes the login and the card.
    owner(f'/requests/{r["id"]}', {'status': 'dismissed'})
    assert open_requests(owner) == [] and b.page()['loginPhone'] == '60199999999'
    assert owner(f'/requests/{r["id"]}', {'status': 'open'}).status_code == 200
    assert owner(f'/requests/{r["id"]}', {'status': 'done'}).status_code == 200
    assert cards(client)[0]['whatsapp'] == '601123456789'
    assert log_in()[1].status_code == 401 and log_in('011-2345 6789')[1].status_code == 200
    assert owner(f'/requests/{r["id"]}', {'status': 'open'}).status_code == 404


def test_number_already_used_by_another_shop(owner):
    a, b = make(owner), make(owner, contactPhone='012-222 2222')
    pa = join(owner, a)
    join(owner, b, 'kedai-contoh-2')
    pa.post('/requests', {'kind': 'number', 'phone': '012-222 2222'})
    r = owner(f'/requests/{open_requests(owner)[0]["id"]}', {'status': 'done'})
    assert (r.status_code, r.json()['detail']) == (409, 'number in use')
    assert pa.page()['loginPhone'] == '60199999999' and len(open_requests(owner)) == 1


# The login number is also the card's, unless the card has its own.
WAS, NEXT = '60199999999', '60122222222'
CARD_NUMBERS = [
    ({'whatsapp': WAS, 'phone': None}, {'whatsapp': NEXT, 'phone': None}),
    ({'whatsapp': WAS, 'phone': WAS}, {'whatsapp': NEXT, 'phone': NEXT}),
    ({'whatsapp': WAS, 'phone': '60300000000'}, {'whatsapp': NEXT, 'phone': '60300000000'}),
    ({'whatsapp': '60160000000', 'phone': WAS}, {'whatsapp': '60160000000', 'phone': NEXT}),
    ({'whatsapp': '60160000000', 'phone': None}, {'whatsapp': '60160000000', 'phone': None})]


def numbers(card):
    return {k: card[k] for k in ('whatsapp', 'phone')}


def ask_number(b, owner, phone=NEXT):
    assert b.post('/requests', {'kind': 'number', 'phone': phone}).status_code == 202
    return f"/requests/{open_requests(owner)[0]['id']}"


def by_the_owner(owner, pid, b):
    return owner(f'/partners/{pid}/details', {**DETAILS, 'contactPhone': NEXT})


def by_request(owner, pid, b):
    return owner(ask_number(b, owner), {'status': 'done'})


@pytest.mark.parametrize('change', [by_the_owner, by_request])
@pytest.mark.parametrize('before,after', CARD_NUMBERS)
def test_the_card_goes_along_with_the_login(owner, client, change, before, after):
    pid = make(owner, content={**CONTENT, **before})
    b = join(owner, pid)
    rev = one(owner, pid)['rev']
    assert change(owner, pid, b).status_code == 200
    p = one(owner, pid)
    assert p['contactPhone'] == NEXT and p['changed'] is False
    assert numbers(p['draft']) == numbers(cards(client)[0]) == after
    # A page that still shows the old card can't put the old number back.
    assert p['rev'] == rev + (before != after)


def test_a_number_waiting_in_the_draft_goes_along(owner, client):
    pid = make(owner, content={**CONTENT, 'whatsapp': WAS})
    draft = {**one(owner, pid)['draft'], 'whatsapp': '60160000000'}
    owner(f'/partners/{pid}/draft', {'rev': one(owner, pid)['rev'], 'content': draft})
    by_the_owner(owner, pid, None)
    assert one(owner, pid)['draft']['whatsapp'] == '60160000000'  # the owner's next number for the card
    assert cards(client)[0]['whatsapp'] == NEXT


def test_details_without_a_new_number_leave_the_card(owner):
    pid = make(owner, content={**CONTENT, 'whatsapp': WAS})
    p = one(owner, pid)
    owner(f'/partners/{pid}/details', {**DETAILS, 'notes': 'lain'})
    assert one(owner, pid) == {**p, 'notes': 'lain'}


def test_a_number_in_use_changes_nothing(owner):
    pid, other = make(owner, content={**CONTENT, 'whatsapp': WAS}), make(owner, contactPhone=NEXT)
    b = join(owner, pid)
    join(owner, other, 'kedai-contoh-2')
    ask_number(b, owner)
    p = one(owner, pid)
    r = by_the_owner(owner, pid, b)
    assert (r.status_code, r.json()['detail']) == (409, 'number in use')
    assert one(owner, pid) == p and len(open_requests(owner)) == 1


def test_typing_the_asked_number_answers_the_request(owner):
    pid = make(owner)
    b = join(owner, pid)
    path = ask_number(b, owner)
    by_the_owner(owner, pid, b)
    assert open_requests(owner) == [] and b.page()['requests'] == []
    assert owner(path, {'status': 'open'}).status_code == 404  # done, not dismissed


def test_another_number_leaves_the_request_open(owner):
    pid = make(owner)
    b = join(owner, pid)
    ask_number(b, owner, '60133333333')
    by_the_owner(owner, pid, b)
    assert [r['value'] for r in open_requests(owner)] == ['60133333333']


def test_a_lost_phone_is_logged_out(owner):
    pid, other = make(owner), make(owner, contactPhone='017-777 7777')
    b, c = join(owner, pid), join(owner, other)
    path = ask_number(b, owner)
    for bad in ({'status': 'dismissed', 'logout': True}, {'status': 'done', 'logout': 'maybe'}):
        assert owner(path, bad).status_code == 422
    assert owner(path, {'status': 'done', 'logout': True}).status_code == 200
    assert b.me().status_code == 401 and c.me().status_code == 200
    assert log_in('012-222 2222')[1].status_code == 200
    assert [a['action'] for a in owner('/log').json()[:2]] == ['partner-logout', 'partner-request']


def test_a_new_number_alone_keeps_the_shop_logged_in(owner):
    b = join(owner, make(owner))
    assert owner(ask_number(b, owner), {'status': 'done'}).status_code == 200
    assert b.page()['loginPhone'] == NEXT


def test_address_request_and_undo_clash(owner):
    pid = make(owner)
    b = join(owner, pid)
    b.post('/requests', {'kind': 'address', 'address': '<b>99</b>, Jalan Lain'})
    r = open_requests(owner)[0]
    assert (r['value'], r['address']) == ('<b>99</b>, Jalan Lain', DETAILS['address'])
    owner(f'/requests/{r["id"]}', {'status': 'dismissed'})
    b.post('/requests', {'kind': 'address', 'address': 'Lagi satu'})
    x = owner(f'/requests/{r["id"]}', {'status': 'open'})
    assert (x.status_code, x.json()['detail']) == (409, 'already open')


NEW_PLACE = {'lat': 3.14, 'lon': 101.75, 'place': 'Pandan Indah, Kuala Lumpur'}


def ask_to_move(owner, pid, **kw):
    b = join(owner, pid)
    r = b.post('/requests', {'kind': 'address', 'address': '88, Jalan Baharu',
                             'lat': 3.14, 'lon': 101.75, **kw})
    assert r.status_code == 202, r.text
    return b, open_requests(owner)[0]


def test_address_request_with_a_pin(owner, client):
    pid = make(owner)
    before = cards(client)[0]
    b, r = ask_to_move(owner, pid)
    assert (b.page()['lat'], b.page()['lon']) == (before['lat'], before['lon'])
    assert (r['lat'], r['lon'], r['nowLat'], r['nowLon'], r['place']) == (
        3.14, 101.75, before['lat'], before['lon'], CONTENT['place'])
    assert cards(client)[0] == before  # asking alone moves nothing
    # The owner's answer, not the request, is what counts.
    path = f'/requests/{r["id"]}'
    assert owner(path, {'status': 'done', 'position': {**NEW_PLACE, 'lat': 3.141}}).status_code == 200
    card = cards(client)[0]
    assert (card['lat'], card['lon'], card['place']) == (3.141, 101.75, NEW_PLACE['place'])
    assert {k: v for k, v in card.items() if k not in ('lat', 'lon', 'place')} == {
        k: v for k, v in before.items() if k not in ('lat', 'lon', 'place')}
    page = b.page()
    assert page['address'] == '88, Jalan Baharu' and page['draft']['place'] == NEW_PLACE['place']
    assert open_requests(owner) == []


def test_moving_keeps_changes_that_wait(owner):
    pid = make(owner)
    b, r = ask_to_move(owner, pid)
    old_rev = b.page()['rev']
    assert b.draft({'name': 'Nama Baharu'}, send=False).status_code == 200
    run('update partners set sent_at = now()')
    owner(f'/requests/{r["id"]}', {'status': 'done', 'position': NEW_PLACE})
    page = b.page()
    assert page['draft']['name'] == 'Nama Baharu' and page['live']['name'] == CONTENT['name']
    assert page['sentAt'] and page['live']['place'] == NEW_PLACE['place']
    assert page['rev'] > old_rev + 1  # an older tab can't put the old place back


def test_marking_an_address_done_without_a_position_moves_nothing(owner, client):
    """What the admin page sends until it has the map."""
    pid = make(owner)
    before = cards(client)
    b, r = ask_to_move(owner, pid, lat=None, lon=None)
    assert (r['lat'], r['lon']) == (None, None)
    assert owner(f'/requests/{r["id"]}', {'status': 'done'}).status_code == 200
    assert cards(client) == before and b.page()['address'] == DETAILS['address']


def test_moving_next_to_a_full_campus_is_refused(owner, client):
    away = {'lat': 5.0, 'lon': 103.0}
    pid = make(owner, contactPhone='012-000 0000', **away)
    for i in range(rules.MOST_PER_CAMPUS):
        make(owner, contactPhone=f'012-111 111{i}')
    b, r = ask_to_move(owner, pid)
    x = owner(f'/requests/{r["id"]}', {'status': 'done', 'position': NEW_PLACE})
    assert (x.status_code, x.json()['detail']) == (409, 'full')
    assert b.page()['address'] == DETAILS['address'] and len(open_requests(owner)) == 1


def test_a_position_only_goes_with_an_address(owner):
    pid = make(owner)
    b = join(owner, pid)
    pin = {'lat': 3.14, 'lon': 101.75}
    for bad in ({'kind': 'continue', **pin}, {'kind': 'number', 'phone': '012-222 2222', **pin},
                {'kind': 'address', 'address': 'A', 'lat': 3.14},
                {'kind': 'address', 'address': 'A', 'lat': 51.5, 'lon': -0.1}):
        assert b.post('/requests', bad).status_code == 422, bad
    b.post('/requests', {'kind': 'continue'})
    path = f'/requests/{open_requests(owner)[0]["id"]}'
    assert owner(path, {'status': 'done', 'position': NEW_PLACE}).status_code == 422
    assert owner(path, {'status': 'dismissed', 'position': NEW_PLACE}).status_code == 422
    assert len(open_requests(owner)) == 1


def test_before_the_pin_migration(owner, client):
    """Everything that sends no pin keeps working until the SQL has run."""
    pid = make(owner)
    b = join(owner, pid)
    for table in ('partner_applications', 'partner_requests'):
        run(f'alter table {table} drop lat, drop lon')
    pin = {'lat': 3.14, 'lon': 101.75}
    try:
        assert client.post('/api/partner-applications', json=FORM).status_code == 201
        assert owner('/applications').json()['waiting'][0]['lat'] is None
        assert client.post('/api/partner-applications', json={**FORM, **pin}).status_code == 503
        assert b.post('/requests', {'kind': 'address', 'address': 'A'}).status_code == 202
        assert open_requests(owner)[0]['lat'] is None and b.me().status_code == 200
        owner(f'/requests/{open_requests(owner)[0]["id"]}', {'status': 'dismissed'})
        assert b.post('/requests', {'kind': 'address', 'address': 'A', **pin}).status_code == 503
    finally:
        sql = Path('migrations/2026-12-26_shop_pin.sql').read_text()
        run(sql)
        run(sql)  # twice is safe
        run(Path('migrations/2026-12-28_rakan_no_shop.sql').read_text())
    assert client.post('/api/partner-applications', json={**FORM, **pin}).status_code == 201


def test_tidy_up(owner, clock):
    pid = make(owner)
    b = join(owner, pid)
    b.post('/requests', {'kind': 'continue'})
    owner(f'/requests/{open_requests(owner)[0]["id"]}', {'status': 'done'})
    b.post('/requests', {'kind': 'address', 'address': 'Baharu'})
    link(owner, pid)
    run('update partner_links set expires_at = now()')
    clock['day'] += timedelta(days=60)
    partners.housekeeping()
    assert len(run('select 1 from partner_requests')) == 2 and run('select 1 from partner_links') == []
    clock['day'] += timedelta(days=60)
    partners.housekeeping()
    assert [r['kind'] for r in run('select kind from partner_requests')] == ['address']


def test_deleting_a_partner_deletes_its_login(shop, owner):
    shop.post('/requests', {'kind': 'continue'})
    link(owner, shop.pid)
    owner(f'/partners/{shop.pid}/end', {})
    assert owner(f'/partners/{shop.pid}/delete', {}).status_code == 200
    assert shop.me().status_code == 401
    for table in ('partner_sessions', 'partner_links', 'partner_requests'):
        assert run(f'select 1 from {table}') == []


# ------------------------------------------------------- before the SQL runs ---
def test_before_the_migration(owner, client):
    """Students and the owner's list keep working; the new parts say 503."""
    pid = make(owner)
    b = join(owner, pid)
    run('drop table partner_requests, partner_sessions, partner_links')
    run('alter table partners drop password_hash, drop sent_at, drop reject_reason, '
        'drop closed_day, drop closed_from, drop closed_to')
    try:
        assert cards(client)[0]['closedUntil'] is None
        assert owner('/partners').status_code == 200
        assert owner('/requests').status_code == 503
        assert owner(f'/partners/{pid}/link', {}).status_code == 503
        assert b.me().status_code == 503
        assert Browser().post('/login', {'phone': '0199999999', 'password': 'x'}).status_code == 503
        assert Browser().post('/forgot', {'phone': '0199999999'}).status_code == 503
        assert owner('/overview').json()['moderation'] is not None
    finally:
        sql = Path('migrations/2026-12-26_rakan_login.sql').read_text()
        run(sql)
        run(sql)  # twice is safe
        # It put back its own list of log actions; the newest list goes last.
        for later in ('2026-12-26_shop_pin', '2026-12-28_bot_key', '2026-12-28_rakan_no_shop',
                      '2026-12-28_ssm_certificate', '2026-12-29_shop_bell'):
            run(Path(f'migrations/{later}.sql').read_text())
    assert owner('/requests').json() == []




def test_a_migration_while_the_api_runs(owner, client):
    """Columns added under open connections must not break the next answers."""
    make(owner)
    for _ in range(40):  # enough for the driver to keep a plan on every connection
        cards(client)
    run('alter table partners add column zz_test text')
    try:
        assert all(client.get('/api/partners').status_code == 200 for _ in range(10))
    finally:
        run('alter table partners drop column zz_test')
