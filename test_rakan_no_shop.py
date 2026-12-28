"""Partner shops without premises: which campuses they reach takes the place of
an address and a pin. Run through dev/test-local.sh, never against production."""
import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import H, clean, client, close_pool, env, password_hash  # noqa: F401
from test_photos import run
from test_rakan import (CHECKS, CONTENT, DETAILS, NO_DATE, UPTM, approve, cards, fresh, make, one,  # noqa: F401
                        owner, waiting)
from test_rakan_login import NEW_PLACE, ask_to_move, fresh_login, join, open_requests  # noqa: F401
from test_rakan_rules import CARD, FORM, row
import rakan_rules as rules

SQL = 'migrations/2026-12-28_rakan_no_shop.sql'
REACH = {'ways': ['visit', 'campus'], 'campuses': ['uptm', 'ukm']}
NO_PLACE = {'address': None, 'lat': None, 'lon': None}
ROAMING = {**{k: v for k, v in DETAILS.items() if k not in NO_PLACE}, 'reach': REACH}
USM = {'lat': 5.3574, 'lon': 100.2998}
FORM_2 = {**{k: v for k, v in FORM.items() if k != 'address'}, 'reach': REACH}


def apply(client, **kw):  # noqa: F811
    return client.post('/api/partner-applications', json={**FORM_2, **kw})


def roam(owner, publish=True, **kw):  # noqa: F811
    """A partner without premises, typed in by the owner."""
    r = owner('/partners', {**ROAMING, **CHECKS, 'agreedOn': '2026-12-24',
                            'certificate': {**NO_DATE, 'addressChecked': True}, **kw})
    assert r.status_code == 201, r.text
    pid = r.json()['id']
    owner(f'/partners/{pid}/draft', {'rev': 1, 'content': CONTENT})
    if publish:
        r = owner(f'/partners/{pid}/publish', {'rev': 2})
        assert r.status_code == 200, r.text
    return pid


def take(owner, aid, campuses=('uptm',), **kw):  # noqa: F811
    return owner(f'/applications/{aid}/approve', {**CHECKS, 'campuses': list(campuses), **kw})


# ------------------------------------------------------------------- rules ---
@pytest.mark.parametrize('bad', [
    {'ways': []}, {'ways': ['post']}, {'ways': ['visit', 'visit']}, {'ways': ['shop']},
    {'campuses': []}, {'campuses': ['uptm', 'uptm']}, {'campuses': ['mars']},
    {'campuses': [c['id'] for c in rules.CAMPUSES[:6]]}, {'notes': 'x'}])
def test_reach_refuses(bad):
    with pytest.raises(ValidationError):
        rules.Reach(**{**REACH, **bad})


def test_reach_accepts():
    rules.Reach(ways=['campus', 'post'], campuses=[c['id'] for c in rules.CAMPUSES[:5]])


@pytest.mark.parametrize('bad', [
    {'address': 'Jalan Rumah'}, {'reach': None}, UPTM,
    {'reach': {**REACH, 'campuses': []}}, {'reach': {**REACH, 'other': 'x' * 81}}])
def test_form_wants_a_shop_or_a_reach(bad):
    with pytest.raises(ValidationError):
        rules.ApplicationIn(**{**FORM_2, **bad})


def test_public_card_says_how_and_where():
    out = rules.public_card(row(lat=None, lon=None, address=None, shop_id=None, reach=REACH),
                            date(2026, 12, 30))
    assert (out['reach'], out['lat'], out['lon']) == (REACH, None, None)
    assert rules.public_card(row(), date(2026, 12, 30))['reach'] is None


def test_campuses_of():
    assert rules.campuses_of({'reach': REACH}) == ['uptm', 'ukm']
    assert 'uptm' in rules.campuses_of({'reach': None, **UPTM})
    assert 'uptm' in rules.campuses_of(UPTM)  # before the SQL has run


# ------------------------------------------------------------ applications ---
def test_an_application_without_premises(client, owner):
    assert apply(client).status_code == 201
    a = waiting(owner)[0]
    assert {k: a[k] for k in NO_PLACE} == NO_PLACE
    assert a['reach'] == {**REACH, 'other': None} and a['area'] == 'Cheras'


def test_a_campus_we_do_not_have_waits(client, owner):
    apply(client, reach={'ways': ['campus'], 'campuses': [], 'other': '  Politeknik\nContoh '})
    a = waiting(owner)[0]
    assert a['reach'] == {'ways': ['campus'], 'campuses': [], 'other': 'Politeknik Contoh'}
    assert take(owner, a['id'], []).status_code == 422  # nowhere to show it yet
    assert owner(f'/applications/{a["id"]}/status', {'status': 'waitlist'}).status_code == 200


def test_the_owner_decides_the_campuses(client, owner):
    apply(client)
    aid = waiting(owner)[0]['id']
    assert take(owner, aid, ['mars']).status_code == 422
    pid = take(owner, aid, ['ukm']).json()['id']
    p = one(owner, pid)
    assert p['reach'] == {'ways': REACH['ways'], 'campuses': ['ukm']}
    assert {k: p[k] for k in NO_PLACE} == NO_PLACE
    assert (p['draft']['place'], p['shopId']) == ('Cheras', None) and p['addressCheckedOn']
    assert run('select 1 from partner_applications') == []


def test_approving_needs_the_right_kind_of_place(client, owner):
    apply(client)
    aid = waiting(owner)[0]['id']
    for r in (approve(owner, aid), take(owner, aid, shopId='o-n1'), take(owner, aid, **UPTM)):
        assert r.status_code == 422
    client.post('/api/partner-applications', json=FORM)
    shop = next(a['id'] for a in waiting(owner) if a['address'])
    assert take(owner, shop).status_code == 422
    assert len(waiting(owner)) == 2 and owner('/partners').json() == []


# ---------------------------------------------------------------- the card ---
def test_the_card_has_no_position(client, owner):
    pid = roam(owner)
    card = cards(client)[0]
    assert (card['id'], card['reach'], card['lat'], card['lon'], card['shopId']) == (
        pid, REACH, None, None, None)
    text = client.get('/api/partners').text
    assert '202601012345' not in text and '60199999999' not in text


@pytest.mark.parametrize('bad', [
    {'address': 'Jalan Rumah'}, UPTM, {'shopId': 'o-n1'}, {'reach': None},
    {'reach': {**REACH, 'campuses': []}}, {'reach': {**REACH, 'other': 'Politeknik'}}])
def test_owner_form_refuses_a_mix(owner, bad):
    r = owner('/partners', {**ROAMING, **CHECKS, 'agreedOn': '2026-12-24', **bad})
    assert r.status_code == 422, bad


def test_a_shop_still_needs_its_place(owner):
    for k in NO_PLACE:
        body = {**DETAILS, **CHECKS, 'agreedOn': '2026-12-24', k: None}
        assert owner('/partners', body).status_code == 422, k


# --------------------------------------------------------- five per campus ---
def test_both_kinds_share_the_five_places(client, owner):
    for _ in range(3):
        make(owner)  # beside UPTM
    for _ in range(2):
        roam(owner, reach={**REACH, 'campuses': ['uptm']})
    apply(client)
    aid = waiting(owner)[0]['id']
    r = take(owner, aid, ['uptm', 'ukm'])
    assert (r.status_code, r.json()['detail']) == (409, 'full') and len(waiting(owner)) == 1
    r = owner('/partners', {**DETAILS, **CHECKS, 'agreedOn': '2026-12-24'})
    assert (r.status_code, r.json()['detail']) == (409, 'full')
    assert take(owner, aid, ['usm']).status_code == 201


def test_only_the_named_campuses_are_used_up(owner):
    for _ in range(5):
        roam(owner, reach={**REACH, 'campuses': ['uptm']})
    make(owner, **USM)
    roam(owner, reach={**REACH, 'campuses': ['ukm']})  # UPTM is full, UKM is not


# ----------------------------------------------------------------- changes ---
def test_changing_the_details_between_the_two(client, owner):
    pid = make(owner, shopId='o-n1')
    assert owner(f'/partners/{pid}/details', ROAMING).status_code == 200
    p = one(owner, pid)
    assert (p['reach'], p['shopId'], p['address']) == (REACH, None, None)
    assert cards(client)[0]['lat'] is None
    assert owner(f'/partners/{pid}/details', DETAILS).status_code == 200
    p = one(owner, pid)
    assert (p['reach'], p['address'], p['lat']) == (None, DETAILS['address'], UPTM['lat'])


def test_a_shop_closes_its_premises(client, owner):
    pid = make(owner, shopId='o-n1')
    b = join(owner, pid)
    assert b.page()['reach'] is None
    before = cards(client)
    r = b.post('/requests', {'kind': 'address', 'area': 'Kajang, Selangor', 'reach': REACH})
    assert r.status_code == 202, r.text
    asked = open_requests(owner)[0]
    assert (asked['value'], asked['reach'], asked['nowReach'], asked['address']) == (
        'Kajang, Selangor', {**REACH, 'other': None}, None, DETAILS['address'])
    assert cards(client) == before  # asking alone changes nothing
    path = f'/requests/{asked["id"]}'
    wrong = owner(path, {'status': 'done', 'position': NEW_PLACE})
    assert (wrong.status_code, wrong.json()['detail']) == (422, 'wrong kind of place')
    r = owner(path, {'status': 'done', 'position': {'place': 'Kajang, Selangor', 'campuses': ['ukm']}})
    assert r.status_code == 200, r.text
    card = cards(client)[0]
    assert (card['reach'], card['lat'], card['place'], card['shopId']) == (
        {'ways': REACH['ways'], 'campuses': ['ukm']}, None, 'Kajang, Selangor', None)
    page = b.page()
    assert (page['address'], page['lat'], page['reach']) == (None, None, card['reach'])
    assert page['draft']['place'] == 'Kajang, Selangor' and open_requests(owner) == []


def test_a_shop_opens_premises(client, owner):
    pid = roam(owner)
    b, asked = ask_to_move(owner, pid)
    assert (asked['reach'], asked['nowReach'], asked['nowLat'], asked['address']) == (
        None, REACH, None, None)
    path = f'/requests/{asked["id"]}'
    wrong = owner(path, {'status': 'done', 'position': {'place': 'X', 'campuses': ['ukm']}})
    assert wrong.status_code == 422
    assert owner(path, {'status': 'done', 'position': NEW_PLACE}).status_code == 200
    card = cards(client)[0]
    assert (card['reach'], card['lat'], card['place']) == (None, 3.14, NEW_PLACE['place'])
    assert b.page()['address'] == '88, Jalan Baharu'


def test_a_new_campus_that_is_full_is_refused(client, owner):
    for _ in range(5):
        make(owner, contactPhone='012-111 1111')
    b = join(owner, roam(owner, reach={**REACH, 'campuses': ['usm']}))
    b.post('/requests', {'kind': 'address', 'area': 'Cheras', 'reach': REACH})
    path = f'/requests/{open_requests(owner)[0]["id"]}'
    r = owner(path, {'status': 'done', 'position': {'place': 'Cheras', 'campuses': ['uptm']}})
    assert (r.status_code, r.json()['detail']) == (409, 'full')
    assert b.page()['reach']['campuses'] == ['usm'] and len(open_requests(owner)) == 1


def test_requests_refuse_a_mix(owner):
    b = join(owner, make(owner))
    ask = {'kind': 'address', 'area': 'Cheras', 'reach': REACH}
    for bad in ({**ask, 'address': 'A'}, {**ask, **UPTM}, {**ask, 'area': None},
                {'kind': 'address', 'address': 'A', 'area': 'Cheras'}, {**ask, 'kind': 'continue'},
                {'kind': 'number', 'phone': '012-222 2222', 'reach': REACH},
                {**ask, 'reach': {**REACH, 'ways': ['post']}}):
        assert b.post('/requests', bad).status_code == 422, bad
    asked = {'status': 'done', 'position': {**NEW_PLACE, 'campuses': ['uptm']}}
    b.post('/requests', ask)
    path = f'/requests/{open_requests(owner)[0]["id"]}'
    assert owner(path, asked).status_code == 422
    assert owner(path, {'status': 'done', 'position': {'place': 'Cheras'}}).status_code == 422


# ---------------------------------------------------- database and rollout ---
def test_the_database_refuses_half_a_place(owner):
    import psycopg
    pid = roam(owner)
    for bad in ("address = 'Jalan Rumah'", 'lat = 3.1, lon = 101.7', 'reach = null',
                "shop_id = 'o-n1'", "reach = 'null'"):
        with pytest.raises(psycopg.errors.CheckViolation):
            run(f'update partners set {bad} where id = %s', pid)


def test_students_and_shops_see_no_change_before_the_migration(client, owner):
    pid = make(owner)
    b = join(owner, pid)
    run('delete from partner_applications')
    for table in ('partner_applications', 'partners', 'partner_requests'):
        run(f'alter table {table} drop reach')
    run('alter table partner_applications alter address set not null')
    run('alter table partners alter address set not null, alter lat set not null, alter lon set not null')
    try:
        assert client.post('/api/partner-applications', json=FORM).status_code == 201
        assert waiting(owner)[0]['reach'] is None and one(owner, pid)['reach'] is None
        assert cards(client)[0]['reach'] is None and b.page()['reach'] is None
        assert b.post('/requests', {'kind': 'address', 'address': 'A', **UPTM}).status_code == 202
        # What needs the new column says so.
        assert apply(client).status_code == 503
        assert owner('/requests').status_code == 503
        assert approve(owner, waiting(owner)[0]['id']).status_code == 503
        assert owner(f'/partners/{pid}/details', DETAILS).status_code == 503
    finally:
        sql = Path(SQL).read_text()
        run(sql)
        run(sql)  # twice is safe
    assert apply(client).status_code == 201
