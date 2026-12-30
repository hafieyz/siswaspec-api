"""Partner shops with many branches: adding, checking, showing, counting, removing.
Run through dev/test-local.sh, never against production. The bucket is fake."""
import threading
from datetime import date, timedelta
from pathlib import Path

import pytest

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import H, clean, client, close_pool, env, password_hash  # noqa: F401
from test_photos import bucket_env, jpeg, run, store  # noqa: F401
from test_rakan import (CHECKS, CONTENT, DETAILS, UPTM, apply, cards, clock, fresh, make,  # noqa: F401
                        one, owner, waiting)
from test_rakan_login import R, Browser, fresh_login, join, open_requests  # noqa: F401
from test_rakan_no_shop import REACH, roam
from test_rakan_notices import bell, told
import bot_notices
import photo_store
import rakan_branches as branches
import rakan_partners as partners
import rakan_rules as rules

SQL = 'migrations/2026-12-31_shop_branches.sql'
DAY = date(2027, 1, 10)  # what the clock fixture says
UKM = {'lat': 2.9241, 'lon': 101.781}
FAR = {'lat': 4.6, 'lon': 101.1}  # no campus within 10 km
BRANCH = {'place': 'Kajang, Selangor', 'address': '8, Jalan Contoh 2, 43000 Kajang', **UKM,
          'hours': 'Mo-Sa 10:00-19:00; Su off', 'phone': '03-8765 0000', 'whatsapp': None}
MAIN_CHAT = '60123456789'


def photo(b, label='front'):
    r = b.post('/branch-photos', content=jpeg(400, 300))
    assert r.status_code == 201, r.text
    return {'id': r.json()['id'], 'label': label}


def form(b, photos=None, **kw):
    return {**BRANCH, 'photos': [photo(b)] if photos is None else photos, **kw}


def add(b, same=True, **kw):
    return b.post('/branches', {'branch': form(b, **kw), 'same': same})


def new(b, **kw):
    r = add(b, **kw)
    assert r.status_code == 201, r.text
    return r.json()['id']


def mine(b, bid=None):
    all_ = b.page()['branches']
    return next(x for x in all_ if x['id'] == bid) if bid else all_


def change(b, bid, rev=None, **kw):
    now = mine(b, bid)
    return b.post(f'/branches/{bid}', {'rev': rev or now['rev'], 'branch': {**now['draft'], **kw}})


def theirs(owner, pid, bid):  # noqa: F811
    return next(x for x in one(owner, pid)['branches'] if x['id'] == bid)


def decide(owner, pid, bid, what, **kw):  # noqa: F811
    body = {'rev': theirs(owner, pid, bid)['rev'], **kw}
    return owner(f'/partners/{pid}/branches/{bid}/{what}', body)


def approve(owner, pid, bid, **kw):  # noqa: F811
    return decide(owner, pid, bid, 'approve', **{'checked': True, 'shopId': None, **kw})


def by_owner(owner, pid, shop_id=None, **kw):  # noqa: F811
    return owner(f'/partners/{pid}/branches',
                 {'branch': {**BRANCH, 'photos': [], **kw}, 'shopId': shop_id})


def shown(client, pid):  # noqa: F811
    """The branches students get with one shop's card."""
    return next(c for c in cards(client) if c['id'] == pid)['branches']


def tap(client, shop, kind='whatsapp'):  # noqa: F811
    assert client.post(f'/api/shops/{shop}/tap/{kind}').status_code == 204
    run('update shop_taps set day = %s', DAY)  # they are counted on the real day


def fill(owner, n, spot):  # noqa: F811
    """n live partners at one place."""
    return [make(owner, contactPhone=f'0111111{i:04}', ssm=f'2026010{i:05}', **spot) for i in range(n)]


@pytest.fixture
def shop(owner, store, clock):  # noqa: F811
    """A live shop near UPTM, logged in, with nothing to read."""
    pid = make(owner)
    b = join(owner, pid)
    b.pid = pid
    run('delete from partner_notices')
    return b


@pytest.fixture
def branch(shop, owner):  # noqa: F811
    """The same shop with an approved branch near UKM."""
    bid = new(shop)
    assert approve(owner, shop.pid, bid).status_code == 200
    run('delete from partner_notices')
    return bid


# ------------------------------------------------------------ a new branch ---
def test_a_new_branch_waits_and_then_shows(shop, owner, client):  # noqa: F811
    assert mine(shop) == [] and shown(client, shop.pid) == []
    bid = new(shop)
    b = mine(shop, bid)
    assert (b['state'], b['live'], b['reason']) == ('waiting', None, None)
    assert b['sentAt'].endswith('Z')
    assert b['draft']['phone'] == '60387650000' and b['draft']['address'] == BRANCH['address']
    assert shown(client, shop.pid) == []

    assert approve(owner, shop.pid, bid).status_code == 200
    b = mine(shop, bid)
    assert (b['state'], b['sentAt'], b['live']) == ('live', None, b['draft'])
    assert shown(client, shop.pid) == [{
        'id': bid, 'shopId': None, **UKM, 'place': 'Kajang, Selangor', 'hours': BRANCH['hours'],
        'phone': '60387650000', 'whatsapp': MAIN_CHAT, 'photos': b['live']['photos'],
        'closedUntil': None}]


def test_nothing_private_or_unchecked_is_public(shop, owner, client):  # noqa: F811
    bid = new(shop, address='Alamat rahsia', place='Kawasan menunggu, Selangor')
    text = client.get('/api/partners').text
    assert 'rahsia' not in text and 'menunggu' not in text and bid not in text
    decide(owner, shop.pid, bid, 'reject', reason='Sebab rahsia')
    assert bid not in client.get('/api/partners').text
    change(shop, bid)
    approve(owner, shop.pid, bid)
    text = client.get('/api/partners').text
    assert 'rahsia' not in text and bid in text


@pytest.mark.parametrize('kw', [
    {'place': ''}, {'address': ''}, {'hours': 'bila-bila'}, {'lat': 51.5}, {'phone': '12'},
    {'whatsapp': 'x'}, {'photos': [{'id': 'f' * 32, 'label': 'front'}]}, {'extra': 1}, {'same': False}])
def test_a_wrong_form_is_refused(shop, kw):
    assert add(shop, **kw).status_code == 422
    assert mine(shop) == []


def test_a_branch_needs_a_photo_and_takes_three(shop):
    r = add(shop, photos=[])
    assert (r.status_code, r.json()['detail']) == (422, {'missing': ['photos']})
    four = [photo(shop) for _ in range(4)]
    assert add(shop, photos=four).status_code == 422
    assert add(shop, photos=four[:3]).status_code == 201


def test_a_photo_of_another_shop_is_refused(shop, owner):  # noqa: F811
    other = join(owner, make(owner, contactPhone='011-1111 0001', ssm='202601099999'))
    assert add(shop, photos=[photo(other)]).status_code == 422


def test_five_branches_at_most_with_the_ones_that_wait(shop, owner):  # noqa: F811
    ids = [new(shop, place=f'Kawasan {i}, Selangor') for i in range(5)]
    decide(owner, shop.pid, ids[0], 'reject', reason='Foto kabur')
    r = add(shop, place='Kawasan 6, Selangor')
    assert (r.status_code, r.json()['detail']) == (409, 'too many branches')
    assert by_owner(owner, shop.pid, place='Kawasan 7, Selangor').status_code == 409
    assert shop.post(f'/branches/{ids[1]}/remove').status_code == 200
    assert add(shop, place='Kawasan 6, Selangor').status_code == 201


@pytest.mark.parametrize('place', ['kajang, selangor', 'Kajang', 'Kajang, Pahang'])
def test_two_branches_never_have_the_same_area(shop, owner, place):  # noqa: F811
    bid = new(shop)
    r = add(shop, place=place)
    assert (r.status_code, r.json()['detail']) == (409, 'same area')
    main = one(owner, shop.pid)['live']['place']
    assert add(shop, place=main).status_code == 409
    other = new(shop, place='Bangi, Selangor')
    assert change(shop, other, place=place).status_code == 409
    assert change(shop, bid, address='9, Jalan Contoh 2').status_code == 200  # its own area is fine


def test_only_a_live_shop_with_premises_has_branches(owner, store, clock):  # noqa: F811
    draft = join(owner, make(owner, publish=False))
    r = add(draft, photos=[])
    assert (r.status_code, r.json()['detail']) == (409, 'not live')
    away = join(owner, roam(owner, contactPhone='011-1111 0002', ssm='202601088888'))
    r = add(away, photos=[])
    assert (r.status_code, r.json()['detail']) == (422, 'wrong kind of place')


def test_a_shop_with_branches_keeps_its_premises(shop, branch, owner):  # noqa: F811
    r = owner(f'/partners/{shop.pid}/details', {
        **{k: DETAILS[k] for k in ('contactName', 'contactPhone', 'ssm', 'notes')},
        'reach': REACH, 'shopId': None})
    assert (r.status_code, r.json()['detail']) == (409, 'has branches')
    assert shop.post('/requests', {'kind': 'address', 'reach': {**REACH, 'other': None},
                                   'area': 'Kajang'}).status_code == 202
    rid = open_requests(owner)[0]['id']
    r = owner(f'/requests/{rid}', {'status': 'done', 'position': {
        'place': 'Kajang, Selangor', 'campuses': REACH['campuses']}})
    assert (r.status_code, r.json()['detail']) == (409, 'has branches')


def test_whatsapp_follows_the_main_branch_unless_it_has_its_own(shop, owner, client):  # noqa: F811
    same = new(shop, whatsapp='012-345 6789')  # the main one's: kept as "the same"
    own = new(shop, place='Bangi, Selangor', whatsapp='012-222 2222')
    assert mine(shop, same)['draft']['whatsapp'] is None
    for bid in (same, own):
        assert approve(owner, shop.pid, bid).status_code == 200
    p = one(owner, shop.pid)
    owner(f'/partners/{shop.pid}/draft', {'rev': p['rev'], 'content': {**p['draft'],
                                                                       'whatsapp': '013-333 3333'}})
    owner(f'/partners/{shop.pid}/publish', {'rev': p['rev'] + 1})
    assert [b['whatsapp'] for b in shown(client, shop.pid)] == ['60133333333', '60122222222']


# ------------------------------------------------------ changing a branch ---
def test_hours_and_phone_show_at_once(shop, branch, client):  # noqa: F811
    assert change(shop, branch, hours='Mo-Su 09:00-18:00', phone=None).status_code == 200
    b = mine(shop, branch)
    assert (b['state'], b['sentAt'], b['draft']) == ('live', None, b['live'])
    now = shown(client, shop.pid)[0]
    assert (now['hours'], now['phone']) == ('Mo-Su 09:00-18:00', None)


@pytest.mark.parametrize('kw', [{'place': 'Bangi, Selangor'}, {'address': '9, Jalan Lain'},
                                {'lat': 2.93}, {'whatsapp': '60122222222'}])
def test_the_rest_waits_and_the_old_stays(shop, branch, owner, client, kw):  # noqa: F811
    before = shown(client, shop.pid)[0]
    assert change(shop, branch, hours='Mo-Su 09:00-18:00', **kw).status_code == 200
    assert shown(client, shop.pid)[0] == {**before, 'hours': 'Mo-Su 09:00-18:00'}
    b = mine(shop, branch)
    assert b['state'] == 'live' and b['sentAt']
    assert {k: v for k, v in b['draft'].items() if v != b['live'][k]} == kw
    assert approve(owner, shop.pid, branch).status_code == 200
    assert mine(shop, branch)['live'] == b['draft']


def test_a_change_put_back_waits_no_longer(shop, branch):
    change(shop, branch, address='9, Jalan Lain')
    assert mine(shop, branch)['sentAt']
    change(shop, branch, address=BRANCH['address'])
    assert mine(shop, branch)['sentAt'] is None


def test_other_hours_do_not_send_a_waiting_change_again(shop, branch):
    change(shop, branch, address='9, Jalan Lain')
    run("update partner_branches set sent_at = '2027-01-01 00:00Z'")
    change(shop, branch, hours='Mo-Su 09:00-18:00')
    assert mine(shop, branch)['sentAt'] == '2027-01-01T00:00:00Z'
    change(shop, branch, address='10, Jalan Lain')
    assert mine(shop, branch)['sentAt'] != '2027-01-01T00:00:00Z'


def test_an_older_page_changes_nothing(shop, branch, owner):  # noqa: F811
    rev = mine(shop, branch)['rev']
    assert change(shop, branch, address='9, Jalan Lain').status_code == 200
    r = change(shop, branch, rev=rev, address='10, Jalan Lain')
    assert (r.status_code, r.json()['detail']) == (409, 'stale')
    for what, more in [('approve', {'checked': True, 'shopId': None}), ('reject', {'reason': 'x'}),
                       ('save', {'branch': {**BRANCH, 'photos': []}, 'shopId': None})]:
        r = owner(f'/partners/{shop.pid}/branches/{branch}/{what}', {'rev': rev, **more})
        assert (r.status_code, r.json()['detail']) == (409, 'stale')
    assert mine(shop, branch)['draft']['address'] == '9, Jalan Lain'


def test_a_rejected_branch_is_fixed_and_sent_again(shop, owner, client):  # noqa: F811
    bid = new(shop)
    assert decide(owner, shop.pid, bid, 'reject', reason='').status_code == 422
    assert decide(owner, shop.pid, bid, 'reject', reason='Foto kabur.').status_code == 200
    b = mine(shop, bid)
    assert (b['state'], b['reason'], b['sentAt']) == ('rejected', 'Foto kabur.', None)
    assert b['draft']['address'] == BRANCH['address']  # nothing it filled in is lost
    assert decide(owner, shop.pid, bid, 'reject', reason='Lagi').status_code == 404
    assert approve(owner, shop.pid, bid).status_code == 404  # nothing waits
    assert change(shop, bid).status_code == 200  # also as it was
    b = mine(shop, bid)
    assert (b['state'], b['reason']) == ('waiting', None)


def test_a_rejected_change_keeps_what_was_typed(shop, branch, owner, client):  # noqa: F811
    change(shop, branch, address='9, Jalan Lain')
    decide(owner, shop.pid, branch, 'reject', reason='Pin tidak sepadan.')
    b = mine(shop, branch)
    assert (b['state'], b['reason'], b['sentAt']) == ('live', 'Pin tidak sepadan.', None)
    assert (b['draft']['address'], b['live']['address']) == ('9, Jalan Lain', BRANCH['address'])
    assert shop.post(f'/branches/{branch}/discard', {'rev': b['rev']}).status_code == 200
    b = mine(shop, branch)
    assert (b['reason'], b['draft']) == (None, b['live'])


def test_only_a_live_branch_has_something_to_go_back_to(shop):
    bid = new(shop)
    r = shop.post(f'/branches/{bid}/discard', {'rev': 1})
    assert (r.status_code, r.json()['detail']) == (409, 'not live')


# ------------------------------------------------------------------ closed ---
def test_each_branch_closes_by_itself(shop, branch, client, clock):  # noqa: F811
    assert shop.post(f'/branches/{branch}/closed-today', {'closed': True}).status_code == 200
    card = next(c for c in cards(client) if c['id'] == shop.pid)
    assert (card['closedUntil'], card['branches'][0]['closedUntil']) == (None, '2027-01-10')
    assert mine(shop, branch)['closedToday'] is True
    assert shop.post(f'/branches/{branch}/closed-today', {'closed': False}).status_code == 200
    assert shop.post(f'/branches/{branch}/closing',
                     {'first': '2027-01-12', 'last': '2027-01-14'}).status_code == 200
    b = mine(shop, branch)
    assert (b['closedToday'], b['closedFrom'], b['closedTo'], b['closedUntil']) == (
        False, '2027-01-12', '2027-01-14', None)
    clock['day'] = date(2027, 1, 13)
    assert shown(client, shop.pid)[0]['closedUntil'] == '2027-01-14'
    assert shop.post(f'/branches/{branch}/closed-today', {'closed': False}).status_code == 200
    assert shown(client, shop.pid)[0]['closedUntil'] is None
    assert shop.post(f'/branches/{branch}/closing',
                     {'first': '2027-01-01', 'last': '2027-01-02'}).status_code == 422


def test_a_branch_nobody_sees_cannot_close(shop):
    bid = new(shop)
    assert shop.post(f'/branches/{bid}/closed-today', {'closed': True}).status_code == 409


# ----------------------------------------------------------------- removing ---
def test_removing_a_branch_deletes_its_photos(shop, branch, client, store):  # noqa: F811
    pic = mine(shop, branch)['live']['photos'][0]['id']
    path = f'/api/partners/{shop.pid}/photo/{pic}'
    assert client.get(path, follow_redirects=False).status_code == 302
    assert any(pic in name for name in store.files)
    assert shop.post(f'/branches/{branch}/remove').status_code == 200
    assert mine(shop) == [] and shown(client, shop.pid) == []
    assert client.get(path).status_code == 404
    assert not any(pic in name for name in store.files)
    assert run('select 1 from partner_branch_photos') == []


def test_a_branch_is_removed_even_while_the_bucket_is_down(shop, branch, client, store, clock):  # noqa: F811
    store.down = True
    assert shop.post(f'/branches/{branch}/remove').status_code == 200
    assert shown(client, shop.pid) == []
    store.down = False
    clock['day'] += timedelta(days=1)
    partners.housekeeping()
    assert run('select 1 from partner_branch_photos') == [] and store.files == {}


def test_photos_of_a_waiting_branch_are_not_public(shop, client, owner):  # noqa: F811
    bid = new(shop)
    pic = mine(shop, bid)['draft']['photos'][0]['id']
    assert client.get(f'/api/partners/{shop.pid}/photo/{pic}').status_code == 404
    assert pic in shop.page()['photoUrls'] and pic in one(owner, shop.pid)['photoUrls']


def test_the_main_card_and_the_branches_keep_their_own_photos(shop, branch, store):  # noqa: F811
    pic = mine(shop, branch)['live']['photos'][0]
    assert shop.post('/photos?label=front', content=jpeg(400, 300)).status_code == 201
    assert shop.draft({'photos': []}, send=False).status_code == 200  # nothing of the branch goes
    assert mine(shop, branch)['live']['photos'] == [pic]
    assert any(pic['id'] in name for name in store.files)
    assert shop.draft({'photos': [pic]}, send=False).status_code == 422  # and it is not the card's


def test_a_photo_taken_out_goes_once_nobody_sees_it(shop, branch, owner, store):  # noqa: F811
    old = mine(shop, branch)['live']['photos'][0]['id']
    fresh_one = photo(shop)
    change(shop, branch, photos=[fresh_one])
    assert any(old in name for name in store.files)  # students still see it
    approve(owner, shop.pid, branch)
    assert not any(old in name for name in store.files)
    assert any(fresh_one['id'] in name for name in store.files)


def test_a_photo_that_was_never_sent_goes_after_a_day(shop, branch, store):  # noqa: F811
    left = photo(shop)
    partners.housekeeping()
    assert any(left['id'] in name for name in store.files)
    run("update partner_branch_photos set created_at = now() - interval '25 hours'")
    partners.housekeeping()
    assert not any(left['id'] in name for name in store.files)
    assert len(run('select 1 from partner_branch_photos')) == 1  # the branch's own


def test_only_so_many_photos_can_wait(shop, monkeypatch):
    monkeypatch.setattr(branches, 'MOST_FILES', 2)
    photo(shop), photo(shop)
    r = shop.post('/branch-photos', content=jpeg(400, 300))
    assert (r.status_code, r.json()['detail']) == (409, 'too many photos')


# ------------------------------------------------------- whose branch it is ---
def test_a_shop_reaches_only_its_own_branches(shop, branch, owner):  # noqa: F811
    other = join(owner, make(owner, contactPhone='011-1111 0001', ssm='202601099999'))
    assert mine(other) == []
    body = {**BRANCH, 'photos': [photo(other)]}
    for path, sent in [('', {'rev': 2, 'branch': body}), ('/remove', {}), ('/discard', {'rev': 2}),
                       ('/closed-today', {'closed': True}), ('/closing', {'first': None, 'last': None})]:
        r = other.post(f'/branches/{branch}{path}', sent)
        assert (r.status_code, r.json()['detail']) == (404, 'not found'), path
    assert mine(shop, branch)['closedToday'] is False


def test_nobody_else_can_write(shop, branch, client):  # noqa: F811
    nobody = Browser()
    assert nobody.post('/branches', {'branch': {**BRANCH, 'photos': []}, 'same': True}).status_code == 401
    assert nobody.post(f'/branches/{branch}/remove').status_code == 401
    assert nobody.post('/branch-photos', content=jpeg(40, 30)).status_code == 401
    assert shop.post(f'/branches/{branch}/remove', headers={}).status_code == 403
    client.cookies.clear()
    assert client.post(f'/admin-api/partners/{shop.pid}/branches/{branch}/remove', headers=H,
                       json={}).status_code == 401


# --------------------------------------------------------- the owner's side ---
def test_the_owner_corrects_the_pin_when_approving(shop, owner, client):  # noqa: F811
    bid = new(shop)
    r = owner(f'/partners/{shop.pid}/branches/{bid}/approve', {'rev': 1, 'shopId': None})
    assert r.status_code == 422  # not checked
    assert approve(owner, shop.pid, bid, lat=2.93, lon=101.78).status_code == 200
    assert (shown(client, shop.pid)[0]['lat'], shown(client, shop.pid)[0]['lon']) == (2.93, 101.78)


def test_the_owner_adds_changes_and_removes_a_branch(shop, owner, client):  # noqa: F811
    r = by_owner(owner, shop.pid)
    assert r.status_code == 201, r.text
    bid = r.json()['id']
    assert shown(client, shop.pid)[0]['photos'] == []  # a photo is asked of the shop only
    assert change(shop, bid, hours='Mo-Su 09:00-18:00').status_code == 200  # which can still set hours
    assert decide(owner, shop.pid, bid, 'save', shopId=None, branch={
        **BRANCH, 'photos': [], 'address': 'Alamat baharu'}).status_code == 200
    b = theirs(owner, shop.pid, bid)
    assert b['state'] == 'live' and b['live'] == b['draft'] and b['live']['address'] == 'Alamat baharu'
    assert owner(f'/partners/{shop.pid}/branches/{bid}/remove', {}).status_code == 200
    assert shown(client, shop.pid) == []
    log = [r['action'] for r in run('select action from admin_log order by id')]
    assert [a for a in log if a.startswith('branch')] == ['branch-add', 'branch-save', 'branch-remove']


def test_the_owner_never_overwrites_a_change_that_waits(shop, branch, owner):  # noqa: F811
    change(shop, branch, address='9, Jalan Lain')
    r = decide(owner, shop.pid, branch, 'save', shopId=None, branch={**BRANCH, 'photos': []})
    assert (r.status_code, r.json()['detail']) == (409, 'stale')


def test_the_owner_can_put_a_rejected_branch_right(shop, owner, client):  # noqa: F811
    bid = new(shop)
    decide(owner, shop.pid, bid, 'reject', reason='Alamat tidak lengkap')
    draft = theirs(owner, shop.pid, bid)['draft']
    assert decide(owner, shop.pid, bid, 'save', shopId=None,
                  branch={**draft, 'address': 'Alamat penuh'}).status_code == 200
    assert mine(shop, bid)['reason'] is None and len(shown(client, shop.pid)) == 1


def test_a_listed_shop_is_one_place_only(shop, owner, client):  # noqa: F811
    bid = new(shop)
    assert approve(owner, shop.pid, bid, shopId='o-n1').status_code == 200
    assert shown(client, shop.pid)[0]['shopId'] == 'o-n1'
    r = by_owner(owner, shop.pid, 'o-n1', place='Bangi, Selangor')
    assert (r.status_code, r.json()['detail']) == (409, 'listing taken')
    r = owner('/partners', {**DETAILS, **CHECKS, 'agreedOn': '2026-12-24', 'shopId': 'o-n1',
                            'contactPhone': '011-1111 0001', 'ssm': '202601099999'})
    assert (r.status_code, r.json()['detail']) == (409, 'listing taken')
    r = owner(f'/partners/{shop.pid}/details', {**DETAILS, 'shopId': 'o-n1'})
    assert (r.status_code, r.json()['detail']) == (409, 'listing taken')
    owner(f'/partners/{shop.pid}/end', {})  # then another shop may have it
    other = make(owner, shopId='o-n1', contactPhone='011-1111 0001', ssm='202601099999')
    r = owner(f'/partners/{shop.pid}/publish', {'rev': one(owner, shop.pid)['rev']})
    assert (r.status_code, r.json()['detail']) == (409, 'listing taken')
    assert one(owner, other)['shopId'] == 'o-n1'


# ------------------------------------------------- 5 partners for a campus ---
def test_a_branch_takes_one_place_at_another_campus(shop, owner, client):  # noqa: F811
    fill(owner, 5, UKM)
    bid = new(shop)
    r = approve(owner, shop.pid, bid)
    assert (r.status_code, r.json()['detail']) == (409, 'full')
    assert mine(shop, bid)['state'] == 'waiting' and shown(client, shop.pid) == []
    assert approve(owner, shop.pid, bid, **FAR).status_code == 200  # no campus there
    b = theirs(owner, shop.pid, bid)
    assert decide(owner, shop.pid, bid, 'save', branch={**b['live'], **UKM}, shopId=None).json()['detail'] == 'full'
    assert by_owner(owner, shop.pid, place='Bangi, Selangor').json()['detail'] == 'full'


def test_a_second_branch_near_the_same_campus_takes_no_new_place(shop, owner):  # noqa: F811
    fill(owner, 4, UPTM)  # with the shop itself: 5
    bid = new(shop, place='Bangi, Selangor', lat=UPTM['lat'] + 0.01, lon=UPTM['lon'])
    assert approve(owner, shop.pid, bid).status_code == 200


def test_branches_hold_their_place_against_other_shops(shop, branch, owner):  # noqa: F811
    fill(owner, 4, UKM)
    r = owner('/partners', {**DETAILS, **CHECKS, **UKM, 'agreedOn': '2026-12-24',
                            'contactPhone': '011-1111 0099', 'ssm': '202601077777'})
    assert (r.status_code, r.json()['detail']) == (409, 'full')
    shop.post(f'/branches/{branch}/remove')
    make(owner, contactPhone='011-1111 0099', ssm='202601077777', **UKM)


def test_a_shop_comes_back_only_when_its_branches_fit(shop, branch, owner, client):  # noqa: F811
    owner(f'/partners/{shop.pid}/end', {})
    fill(owner, 5, UKM)
    back = f'/partners/{shop.pid}/publish', {'rev': one(owner, shop.pid)['rev']}
    assert owner(*back).json()['detail'] == 'full'
    assert owner(f'/partners/{shop.pid}/branches/{branch}/remove', {}).status_code == 200
    assert owner(*back).status_code == 200


def test_two_shops_never_take_the_last_place_together(shop, owner):  # noqa: F811
    fill(owner, 4, UKM)
    bid = new(shop)
    late = make(owner, publish=False, contactPhone='011-1111 0099', ssm='202601077777', **FAR)
    run('update partners set lat = %s, lon = %s where id = %s', UKM['lat'], UKM['lon'], late)
    ready, done = threading.Barrier(2), []

    def go(act):
        ready.wait()
        try:
            act()
            done.append('ok')
        except partners.Full:
            done.append('full')
    threads = [threading.Thread(target=go, args=(act,)) for act in (
        lambda: branches.approve(shop.pid, bid, 1, None, None, None), lambda: partners.publish(late, 2))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(done) == ['full', 'ok']


# ------------------------------------------------- together with the shop ---
def test_branches_go_and_come_back_with_the_shop(shop, branch, owner, client):  # noqa: F811
    pic = mine(shop, branch)['live']['photos'][0]['id']
    for what in ('hide', 'end'):
        assert owner(f'/partners/{shop.pid}/{what}', {}).status_code == 200
        assert cards(client) == []
        assert client.get(f'/api/partners/{shop.pid}/photo/{pic}').status_code == 404
        assert owner(f'/partners/{shop.pid}/publish',
                     {'rev': one(owner, shop.pid)['rev']}).status_code == 200
        assert [b['id'] for b in shown(client, shop.pid)] == [branch]


def test_deleting_the_shop_deletes_its_branches(shop, branch, owner, store):  # noqa: F811
    photo(shop)
    owner(f'/partners/{shop.pid}/end', {})
    store.down = True
    assert owner(f'/partners/{shop.pid}/delete', {}).status_code == 503
    assert len(run('select 1 from partner_branches')) == 1
    store.down = False
    assert owner(f'/partners/{shop.pid}/delete', {}).status_code == 200
    assert store.files == {}
    assert run('select 1 from partner_branches') == [] and run('select 1 from partner_branch_photos') == []


# -------------------------------------------------------------------- taps ---
def test_taps_are_counted_for_each_branch_and_together(shop, branch, owner, client):  # noqa: F811
    tap(client, shop.pid), tap(client, branch), tap(client, branch, 'directions')
    waiting_one = new(shop, place='Bangi, Selangor')
    tap(client, waiting_one)  # nobody can see it: not counted
    for p in (shop.page(), one(owner, shop.pid)):
        assert (p['taps']['thisMonth']['whatsapp'], p['taps']['thisMonth']['directions']) == (2, 1)
        assert p['mainTaps']['thisMonth']['whatsapp'] == 1
        b = next(b for b in p['branches'] if b['id'] == branch)
        assert (b['taps']['thisMonth']['whatsapp'], b['taps']['thisMonth']['directions']) == (1, 1)


def test_a_listed_branch_counts_under_its_listing(shop, owner, client):  # noqa: F811
    bid = new(shop)
    approve(owner, shop.pid, bid, shopId='o-n1')
    tap(client, 'o-n1')
    assert mine(shop, bid)['taps']['thisMonth']['whatsapp'] == 1


# ------------------------------------------------------------ who is told ---
def test_the_bell_tells_about_a_branch(shop, owner):  # noqa: F811
    bid = new(shop)
    fact = {'branch': bid, 'place': 'Kajang, Selangor'}
    decide(owner, shop.pid, bid, 'reject', reason='Foto kabur.')
    assert told(shop) == [{'kind': 'branchNo', **fact, 'reason': 'Foto kabur.', 'first': True}]
    change(shop, bid)
    approve(owner, shop.pid, bid)
    assert told(shop) == [{'kind': 'branch', **fact}]  # the answer before it is out of date
    change(shop, bid, address='9, Jalan Lain')
    decide(owner, shop.pid, bid, 'reject', reason='Pin salah.')
    assert told(shop)[0] == {'kind': 'branchNo', **fact, 'reason': 'Pin salah.', 'first': False}
    change(shop, bid)
    approve(owner, shop.pid, bid)
    assert told(shop) == [{'kind': 'branchChanged', **fact}]


def test_the_bell_tells_what_the_owner_did(shop, owner):  # noqa: F811
    bid = by_owner(owner, shop.pid).json()['id']
    fact = {'kind': 'branchEdited', 'branch': bid, 'place': 'Kajang, Selangor'}
    assert told(shop) == [{**fact, 'how': 'added'}]
    decide(owner, shop.pid, bid, 'save', shopId=None, branch={**BRANCH, 'photos': [], 'address': 'x'})
    assert told(shop) == [{**fact, 'how': 'changed'}]
    owner(f'/partners/{shop.pid}/branches/{bid}/remove', {})
    assert told(shop) == [{**fact, 'how': 'removed'}]
    bid = new(shop)
    shop.post(f'/branches/{bid}/remove')
    assert len(told(shop)) == 1  # its own work is no news


def test_removing_a_branch_takes_its_unread_answer_along(shop, owner):  # noqa: F811
    bid = new(shop)
    decide(owner, shop.pid, bid, 'reject', reason='Foto kabur.')
    shop.post(f'/branches/{bid}/remove')
    assert told(shop) == []


def test_the_owner_hears_of_a_branch_that_waits(shop, owner):  # noqa: F811
    def texts():
        out = bot_notices.current()
        return [n['text'].split(' Buka')[0] for n in out['notices'] if n['id'].startswith('branch:')], out['waiting']

    def to_do():
        with partners.db.pool().connection() as conn:
            return partners.reminders(conn)['branches']
    assert (texts(), to_do()) == (([], None), 0)
    bid = new(shop)
    assert texts() == (['Kedai Komputer Contoh hantar cawangan baharu di Kajang, Selangor untuk disemak.'],
                       '1 cawangan untuk disemak')
    assert to_do() == 1
    approve(owner, shop.pid, bid)
    assert (texts(), to_do()) == (([], None), 0)
    change(shop, bid, address='9, Jalan Lain')
    assert texts()[0] == ['Kedai Komputer Contoh hantar perubahan cawangan Kajang, Selangor untuk disemak.']
    owner(f'/partners/{shop.pid}/hide', {})
    assert (texts(), to_do()) == (([], None), 0)  # nothing to decide while the shop is hidden


# ---------------------------------------------- an application that is one ---
def test_an_application_with_a_partners_ssm_may_be_a_branch(shop, owner, client):  # noqa: F811
    apply(client, ssm='2026-0101-2345', shopName='Kedai lain')
    apply(client, ssm='202601055555', whatsapp='011-1111 0003')
    by_name = {a['shopName']: a for a in waiting(owner)}
    assert by_name['Kedai lain']['branchOf'] == 'Kedai Komputer Contoh'
    assert by_name['Kedai Komputer Contoh']['branchOf'] is None
    aid = by_name['Kedai lain']['id']
    r = owner(f'/applications/{aid}/status', {'status': 'rejected', 'reason': 'branch'})
    assert r.status_code == 200, r.text
    owner(f'/partners/{shop.pid}/end', {})
    apply(client, ssm='202601012345', shopName='Kedai ketiga', whatsapp='011-1111 0004')
    assert next(a for a in waiting(owner) if a['shopName'] == 'Kedai ketiga')['branchOf'] is None


# ------------------------------------------------------------- without SQL ---
def test_without_the_migration_the_rest_still_works(shop, owner, client):  # noqa: F811
    for table in ('partner_branches', 'partner_branch_photos'):
        run(f'alter table {table} rename to {table}_away')
    branches._found = False
    try:
        assert cards(client)[0]['branches'] == [] and shop.page()['branches'] == []
        assert one(owner, shop.pid)['branches'] == []
        assert shop.draft({'name': 'Kedai B'}, send=False).status_code == 200
        assert owner(f'/partners/{shop.pid}/publish',
                     {'rev': one(owner, shop.pid)['rev']}).status_code == 200
        assert shop.post('/branches', {'branch': {**BRANCH, 'photos': []}, 'same': True}).status_code == 503
        tap(client, shop.pid)
        partners.housekeeping()
        assert bot_notices.current()['waiting'] is None
        owner(f'/partners/{shop.pid}/end', {})
        assert owner(f'/partners/{shop.pid}/delete', {}).status_code == 200
    finally:
        for table in ('partner_branches', 'partner_branch_photos'):
            run(f'alter table {table}_away rename to {table}')


def test_the_migration_runs_twice():
    run(Path(SQL).read_text())
    run(Path(SQL).read_text())
