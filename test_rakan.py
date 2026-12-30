"""Rakan: applications, approval, partner cards. Run through dev/test-local.sh,
never against production. The bucket is always fake."""
import threading
from datetime import date, timedelta

import pytest

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import H, clean, client, close_pool, env, password_hash, signed_in  # noqa: F401
from test_photos import bucket_env, jpeg, run, store  # noqa: F401
from test_rakan_rules import CARD, FORM
import main
import photo_store
import rakan_partners as partners
import rakan_rules as rules
import shop_taps

UPTM = {'lat': 3.1276, 'lon': 101.7374}
CHECKS = {'ssmChecked': True, 'addressChecked': True}
DETAILS = {'contactName': 'Contoh', 'contactPhone': '019-999 9999', 'ssm': '202601012345',
           'address': '12, Jalan Contoh', **UPTM, 'shopId': None, 'notes': 'nota rahsia'}
CONTENT = {**CARD, 'photos': []}
NO_DATE = {'matches': True, 'expiresOn': None}  # an SSM certificate the owner has seen


@pytest.fixture(autouse=True)
def fresh():
    def wipe():
        run('truncate partner_applications, partners cascade')
        run('truncate shop_taps')
        main.limiter.reset()
        shop_taps._seen.clear()
        partners._kept_on = None
    wipe()
    yield
    wipe()


@pytest.fixture
def clock(monkeypatch):
    now = {'day': date(2027, 1, 10)}
    monkeypatch.setattr(rules, 'today', lambda: now['day'])
    return now


@pytest.fixture
def owner(clean, client, env):  # noqa: F811
    signed_in(client, env)

    def call(path, body=None, method=None, **kw):
        method = method or ('GET' if body is None and not kw else 'POST')
        return client.request(method, '/admin-api' + path, headers=H,
                                 **({'json': body} if body is not None else {}), **kw)
    call.client = client
    return call


def apply(client, **kw):
    return client.post('/api/partner-applications', json={**FORM, **kw})


def waiting(owner):
    return owner('/applications').json()['waiting']


def approve(owner, app_id, **kw):
    return owner(f'/applications/{app_id}/approve', {**CHECKS, **UPTM, 'shopId': None, **kw})


def make(owner, content=CONTENT, publish=True, **kw):
    """A partner the owner typed in, published unless told otherwise."""
    r = owner('/partners', {**DETAILS, **CHECKS, 'agreedOn': '2026-12-24',
                            'certificate': NO_DATE, **kw})
    assert r.status_code == 201, r.text
    pid = r.json()['id']
    if content:
        assert owner(f'/partners/{pid}/draft', {'rev': 1, 'content': content}).status_code == 200
    if publish:
        r = owner(f'/partners/{pid}/publish', {'rev': 2})
        assert r.status_code == 200, r.text
    return pid


def one(owner, pid):
    return next(p for p in owner('/partners').json() if p['id'] == pid)


def cards(client):
    r = client.get('/api/partners')
    assert r.status_code == 200
    return r.json()['partners']


# ------------------------------------------------------------ applications ---
def test_application_is_kept(client, owner):
    r = apply(client)
    assert (r.status_code, r.json()) == (201, {'accepted': True})
    a = waiting(owner)[0]
    assert (a['shopName'], a['contactPhone'], a['status'], a['repeat']) == (
        'Kedai Komputer Contoh', '60123456789', 'new', False)
    assert a['services'] == ['windows', 'ssd'] and a['createdAt'].endswith('Z')


def test_an_application_keeps_the_pin_the_shop_placed(client, owner):
    assert apply(client, **UPTM).status_code == 201
    assert {k: waiting(owner)[0][k] for k in UPTM} == UPTM


def test_an_application_without_a_pin_still_arrives(client, owner):
    assert apply(client).status_code == 201  # the map did not load, or the older form
    assert (waiting(owner)[0]['lat'], waiting(owner)[0]['lon']) == (None, None)


@pytest.mark.parametrize('pin', [{'lat': 3.1}, {'lon': 101.7}, {'lat': 51.5, 'lon': -0.1},
                                 {'lat': 101.7374, 'lon': 3.1276}, {'lat': 'x', 'lon': 101.7}])
def test_half_a_pin_or_one_outside_malaysia_is_refused(client, pin):
    assert apply(client, **pin).status_code == 422
    assert run('select 1 from partner_applications') == []


def test_the_owner_decides_the_position(client, owner):
    """The shop's pin is only a suggestion: approving always sends a position."""
    apply(client, **UPTM)
    aid = waiting(owner)[0]['id']
    assert owner(f'/applications/{aid}/approve', {**CHECKS, 'shopId': None}).status_code == 422
    pid = approve(owner, aid, lat=3.13).json()['id']
    assert (one(owner, pid)['lat'], one(owner, pid)['lon']) == (3.13, UPTM['lon'])


def test_bad_form_and_bot(client):
    assert apply(client, agreeStore=False).status_code == 422
    r = apply(client, website='http://spam')
    assert (r.status_code, r.json()) == (201, {'accepted': True})
    assert run('select 1 from partner_applications') == []


def test_a_repeat_is_shown_to_the_owner_only(client, owner):
    first = apply(client)
    again = apply(client, shopName='Lain', whatsapp='+60 12-345 6789', ssm='999999')
    assert (again.status_code, again.json()) == (first.status_code, first.json())
    apply(client, shopName='Tiga', whatsapp='013-333 3333', ssm='888888')
    assert {a['shopName']: a['repeat'] for a in waiting(owner)} == {
        'Kedai Komputer Contoh': True, 'Lain': True, 'Tiga': False}


def test_a_partner_applying_again_is_a_repeat(client, owner):
    make(owner)
    apply(client, whatsapp='019-9999999', ssm='777777')
    assert waiting(owner)[0]['repeat'] is True


def test_form_is_limited_per_visitor(client):
    codes = [client.post('/api/partner-applications', json=FORM,
                         headers={'X-Forwarded-For': '203.0.113.5'}).status_code for _ in range(4)]
    assert codes == [201, 201, 201, 429]
    assert client.post('/api/partner-applications', json=FORM,
                       headers={'X-Forwarded-For': '203.0.113.6'}).status_code == 201


def test_form_pauses_when_too_many_wait(client, monkeypatch):
    import rakan_applications
    monkeypatch.setattr(rakan_applications, 'WAITING_MAX', 1)
    assert [apply(client).status_code for _ in range(2)] == [201, 503]


def test_decisions_and_undo(client, owner):
    apply(client)
    aid = waiting(owner)[0]['id']
    path = f'/applications/{aid}/status'
    assert owner(path, {'status': 'info'}).status_code == 200
    assert waiting(owner)[0]['status'] == 'info'
    assert owner(path, {'status': 'rejected'}).status_code == 422  # needs a reason
    assert owner(path, {'status': 'new', 'reason': 'ssm'}).status_code == 422
    assert owner(path, {'status': 'rejected', 'reason': 'ssm'}).status_code == 200
    body = owner('/applications').json()
    assert body['waiting'] == [] and body['rejected'][0]['reason'] == 'ssm'
    assert owner(path, {'status': 'new'}).status_code == 200
    assert waiting(owner)[0]['reason'] is None
    assert owner('/applications/nope/status', {'status': 'info'}).status_code == 404
    assert owner(f'/applications/{aid}/delete', method='POST').status_code == 200
    assert run('select 1 from partner_applications') == []


def test_approve_needs_both_checks(client, owner):
    apply(client)
    aid = waiting(owner)[0]['id']
    assert approve(owner, aid, ssmChecked=False).status_code == 422
    assert approve(owner, aid, lat=51.5).status_code == 422
    assert owner('/partners').json() == []


def test_approve_keeps_every_service_the_shop_ticked(client, owner):
    apply(client, services=list(rules.SERVICES))
    pid = approve(owner, waiting(owner)[0]['id']).json()['id']
    p = one(owner, pid)
    assert [s['key'] for s in p['draft']['services']] == list(rules.SERVICES)
    assert owner(f'/partners/{pid}/draft', {'rev': p['rev'], 'content': p['draft']}).status_code == 200


def test_approve_makes_a_draft_nobody_can_see(client, owner):
    apply(client)
    aid = waiting(owner)[0]['id']
    r = approve(owner, aid, shopId='o-n1')
    assert r.status_code == 201
    p = one(owner, r.json()['id'])
    assert (p['state'], p['shopId'], p['contactPhone'], p['endsOn']) == (
        'draft', 'o-n1', '60123456789', None)
    assert p['draft']['name'] == 'Kedai Komputer Contoh' and p['live'] is None
    assert [s['key'] for s in p['draft']['services']] == ['windows', 'ssd']
    assert cards(client) == [] and run('select 1 from partner_applications') == []
    assert approve(owner, aid).status_code == 404


# -------------------------------------------------------- publish and card ---
def test_form_to_card_to_end(client, owner, clock):
    apply(client)
    pid = approve(owner, waiting(owner)[0]['id']).json()['id']
    r = owner(f'/partners/{pid}/publish', {'rev': 1})
    assert r.status_code == 422 and r.json()['detail'] == {'missing': ['hours', 'certificate']}
    owner(f'/partners/{pid}/certificate/seen', NO_DATE)
    assert owner(f'/partners/{pid}/draft', {'rev': 1, 'content': CONTENT}).json() == {'rev': 2}
    assert owner(f'/partners/{pid}/publish', {'rev': 2}).status_code == 200
    card = cards(client)[0]
    assert card['name'] == 'Kedai Komputer Contoh' and card['offer']['code'] == 'UPTM10'
    p = one(owner, pid)
    assert (p['state'], p['startsOn'], p['endsOn']) == ('live', '2027-01-10', '2027-04-10')
    assert owner(f'/partners/{pid}/end', {}).status_code == 200
    assert cards(client) == [] and one(owner, pid)['state'] == 'ended'
    assert [r['action'] for r in run("select action from admin_log where action <> 'login' order by id")] == [
        'application-approve', 'certificate-seen', 'partner-draft', 'partner-publish',
        'partner-end']


def test_nothing_private_is_public(client, owner):
    make(owner, contactName='RAHSIA SATU', ssm='202699998888', address='RAHSIA DUA')
    text = client.get('/api/partners').text
    for private in ('RAHSIA', '202699998888', '60199999999', 'nota', 'plan', 'ends', 'rev'):
        assert private not in text
    assert '60123456789' in text  # the number the shop chose for its card


def test_an_edit_is_not_public_until_published(client, owner):
    pid = make(owner)
    owner(f'/partners/{pid}/draft', {'rev': 2, 'content': {**CONTENT, 'name': 'Nama Baharu'}})
    assert cards(client)[0]['name'] == 'Kedai Komputer Contoh'
    assert one(owner, pid)['changed'] is True
    owner(f'/partners/{pid}/publish', {'rev': 3})
    assert cards(client)[0]['name'] == 'Nama Baharu' and one(owner, pid)['changed'] is False


def test_an_older_tab_is_refused(owner):
    pid = make(owner, publish=False)
    for path, body in (('draft', {'rev': 1, 'content': {}}), ('publish', {'rev': 1})):
        r = owner(f'/partners/{pid}/{path}', body)
        assert (r.status_code, r.json()['detail']) == (409, 'stale')
    assert one(owner, pid)['draft']['name'] == 'Kedai Komputer Contoh'


def test_card_stops_after_the_extra_days(client, owner, clock):
    pid = make(owner)
    clock['day'] = date(2027, 4, 17)
    assert len(cards(client)) == 1
    clock['day'] = date(2027, 4, 18)
    assert cards(client) == [] and one(owner, pid)['state'] == 'stopped'


def test_hide_keeps_the_dates(client, owner, clock):
    pid = make(owner)
    assert owner(f'/partners/{pid}/hide', {}).status_code == 200
    assert cards(client) == [] and one(owner, pid)['state'] == 'draft'
    clock['day'] = date(2027, 2, 10)
    assert owner(f'/partners/{pid}/publish', {'rev': 2}).status_code == 200
    assert one(owner, pid)['endsOn'] == '2027-04-10' and len(cards(client)) == 1


def test_coming_back_needs_a_new_date(client, owner, clock):
    pid = make(owner)
    owner(f'/partners/{pid}/end', {})
    clock['day'] = date(2027, 6, 1)
    r = owner(f'/partners/{pid}/publish', {'rev': 2})
    assert (r.status_code, r.json()['detail']) == (409, 'end date passed')
    paid = {'plan': 'paid', 'amountRm': 30, 'paidOn': '2027-06-01', 'endsOn': '2027-07-01'}
    assert owner(f'/partners/{pid}/term', paid).status_code == 200
    assert cards(client) == []
    assert owner(f'/partners/{pid}/publish', {'rev': 2}).status_code == 200
    assert client.get('/api/partners').json()['feePaid'] is True


def test_fee_note_only_when_someone_pays(client, owner):
    make(owner)
    assert client.get('/api/partners').json()['feePaid'] is False


@pytest.mark.parametrize('bad', [
    {'plan': 'paid', 'endsOn': '2027-07-01'},
    {'plan': 'trial', 'amountRm': 30, 'paidOn': '2026-12-01', 'endsOn': '2027-07-01'},
    {'plan': 'trial', 'endsOn': '2099-01-01'}])
def test_term_refuses(owner, bad):
    pid = make(owner, publish=False)
    assert owner(f'/partners/{pid}/term', bad).status_code == 422


def test_details_change(client, owner):
    pid = make(owner)
    r = owner(f'/partners/{pid}/details', {**DETAILS, 'lat': 3.13, 'notes': 'baharu'})
    assert r.status_code == 200
    assert one(owner, pid)['notes'] == 'baharu' and cards(client)[0]['lat'] == 3.13


def test_a_listing_has_one_partner(owner):
    pid = make(owner, shopId='o-n1')
    r = owner('/partners', {**DETAILS, **CHECKS, 'agreedOn': '2026-12-24', 'shopId': 'o-n1'})
    assert (r.status_code, r.json()['detail']) == (409, 'listing taken')
    owner(f'/partners/{pid}/end', {})
    make(owner, shopId='o-n1')
    r = owner(f'/partners/{pid}/publish', {'rev': 2})  # the old one can't take it back
    assert (r.status_code, r.json()['detail']) == (409, 'listing taken')


# --------------------------------------------------------- five per campus ---
def test_a_sixth_partner_is_refused(client, owner):
    for _ in range(5):
        make(owner)
    apply(client)
    aid = waiting(owner)[0]['id']
    r = approve(owner, aid)
    assert (r.status_code, r.json()['detail']) == (409, 'full')
    assert len(waiting(owner)) == 1  # still there, for the waiting list
    assert approve(owner, aid, lat=5.3574, lon=100.2998).status_code == 201  # USM has room


def test_moving_a_live_shop_counts_too(owner):
    for _ in range(5):
        make(owner)
    far = make(owner, lat=5.3574, lon=100.2998)
    r = owner(f'/partners/{far}/details', DETAILS)
    assert (r.status_code, r.json()['detail']) == (409, 'full')
    assert one(owner, far)['lat'] == 5.3574


def test_extending_a_stopped_card_counts_too(client, owner, clock):
    old = make(owner)
    clock['day'] = date(2027, 5, 1)
    for _ in range(5):
        make(owner)
    later = {'plan': 'trial', 'endsOn': '2027-08-01'}
    r = owner(f'/partners/{old}/term', later)
    assert (r.status_code, r.json()['detail']) == (409, 'full')
    assert len(cards(client)) == 5


def test_two_at_once_cannot_make_six(owner):
    pids = [make(owner, lat=5.3574, lon=100.2998, publish=False) for _ in range(2)]
    for _ in range(4):
        make(owner)
    run('update partners set lat = %s, lon = %s where id = any(%s)', UPTM['lat'], UPTM['lon'], pids)
    results, barrier = [], threading.Barrier(2, timeout=10)

    def go(pid):
        barrier.wait()
        try:
            partners.publish(pid, 2)
            results.append('published')
        except partners.Full:
            results.append('full')
    threads = [threading.Thread(target=go, args=(p,)) for p in pids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ['full', 'published']


# ------------------------------------------------------------------ photos ---
def add_photo(owner, pid, data=None, label='front'):
    return owner(f'/partners/{pid}/photos?label={label}', method='POST',
                 content=jpeg(900, 600) if data is None else data)


def see(client, pid, photo, size='card'):
    return client.get(f'/api/partners/{pid}/photo/{photo}', params={'size': size},
                      follow_redirects=False)


def test_photo_is_public_only_when_published(client, owner, store):
    pid = make(owner)
    r = add_photo(owner, pid)
    assert r.status_code == 201 and r.json()['rev'] == 3
    photo = r.json()['id']
    assert see(client, pid, photo).status_code == 404 and cards(client)[0]['photos'] == []
    p = one(owner, pid)
    assert p['draft']['photos'] == [{'id': photo, 'label': 'front'}]
    assert photo in p['photoUrls'][photo]['card']
    owner(f'/partners/{pid}/publish', {'rev': 3})
    r = see(client, pid, photo, 'full')
    assert r.status_code == 302 and f'partners/{photo}-full.webp' in r.headers['location']


def test_photo_taken_off_stays_until_publish_then_goes(client, owner, store):
    pid = make(owner)
    photo = add_photo(owner, pid).json()['id']
    owner(f'/partners/{pid}/publish', {'rev': 3})
    owner(f'/partners/{pid}/draft', {'rev': 3, 'content': CONTENT})
    assert see(client, pid, photo).status_code == 302 and len(store.files) == 2
    owner(f'/partners/{pid}/publish', {'rev': 4})
    assert see(client, pid, photo).status_code == 404
    assert store.files == {} and run('select 1 from partner_photos') == []


def test_photo_limits(owner, store):
    pid = make(owner, publish=False)
    assert add_photo(owner, pid, b'<svg/>').status_code == 422
    assert add_photo(owner, pid, label='x').status_code == 422
    assert add_photo(owner, 'rk-' + '0' * 12).status_code == 404
    assert [add_photo(owner, pid).status_code for _ in range(6)] == [201] * 5 + [409]
    assert len(store.files) == 10  # the refused sixth left nothing behind


def test_a_card_cannot_use_another_shops_photo(owner, store):
    a, b = make(owner, publish=False), make(owner, publish=False)
    photo = add_photo(owner, a).json()['id']
    r = owner(f'/partners/{b}/draft', {'rev': 2, 'content': {
        **CONTENT, 'photos': [{'id': photo, 'label': 'front'}]}})
    assert r.status_code == 422


def test_bucket_down_is_tried_again(client, owner, store):
    pid = make(owner)
    add_photo(owner, pid)
    store.down = True
    assert owner(f'/partners/{pid}/draft', {'rev': 3, 'content': CONTENT}).status_code == 200
    assert len(store.files) == 2
    owner(f'/partners/{pid}/end', {})
    assert owner(f'/partners/{pid}/delete', {}).status_code == 503
    store.down = False
    partners.housekeeping()
    assert store.files == {}


def test_photos_off_still_publishes(client, owner, monkeypatch):
    for name in photo_store.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    pid = make(owner)
    assert len(cards(client)) == 1 and add_photo(owner, pid).status_code == 503


# --------------------------------------------------------------- retention ---
def test_old_applications_go(client, clock):
    def old(name, status, reason, days):
        run('insert into partner_applications (id, shop_name, address, area, contact_name, '
            'contact_phone, ssm, ssm_key, services, status, reason, decided_at) values '
            "(%s, %s, 'a', 'a', 'a', '60123456789', '12345', '12345', '{ssd}', %s, %s, "
            '%s::date)', name, name, status, reason, clock['day'] - timedelta(days=days))
    old('keep-rejected', 'rejected', 'ssm', 89)
    old('drop-rejected', 'rejected', 'ssm', 91)
    old('keep-area', 'rejected', 'area', 360)
    old('drop-area', 'rejected', 'area', 367)
    old('keep-list', 'waitlist', None, 360)
    old('drop-list', 'waitlist', None, 367)
    old('keep-info', 'info', None, 900)
    client.get('/api/partners')  # any visit starts the daily tidy-up
    assert {r['id'] for r in run('select id from partner_applications')} == {
        'keep-rejected', 'keep-area', 'keep-list', 'keep-info'}


def test_old_partners_go(client, owner, store, clock):
    ended, stopped = make(owner), make(owner)
    add_photo(owner, ended)
    owner(f'/partners/{ended}/end', {})  # 10 Jan 2027; the other stops on 17 Apr
    clock['day'] = date(2028, 1, 10)
    partners.housekeeping()
    assert len(run('select 1 from partners')) == 2
    clock['day'] = date(2028, 1, 11)
    partners.housekeeping()
    assert [r['id'] for r in run('select id from partners')] == [stopped] and store.files == {}
    clock['day'] = date(2028, 4, 18)
    partners.housekeeping()
    assert run('select 1 from partners') == []


def test_a_failed_tidy_up_does_not_start_the_year_again(owner, store, clock):
    pid = make(owner)  # stops on 17 Apr 2027 by itself
    add_photo(owner, pid)
    clock['day'] = date(2028, 4, 18)
    store.down = True
    partners.housekeeping()
    assert len(run('select 1 from partners')) == 1
    store.down, clock['day'] = False, date(2028, 4, 19)
    partners.housekeeping()
    assert run('select 1 from partners') == [] and store.files == {}


def test_delete_needs_end_first(owner):
    pid = make(owner)
    r = owner(f'/partners/{pid}/delete', {})
    assert (r.status_code, r.json()['detail']) == (409, 'end it first')
    owner(f'/partners/{pid}/end', {})
    assert owner(f'/partners/{pid}/delete', {}).status_code == 200
    assert owner('/partners').json() == []


# ---------------------------------------------------- taps, overview, doors ---
def tap(client, shop, kind):
    return client.post(f'/api/shops/{shop}/tap/{kind}').status_code


def test_partner_taps_need_a_live_partner(client, owner):
    pid = make(owner, publish=False)
    listed = make(owner, shopId='o-n1')
    for shop in (pid, listed, 'o-n1', 'o-n2'):
        for kind in ('whatsapp', 'open', 'code', 'website', 'social'):
            assert tap(client, shop, kind) == 204
    assert {r['shop_id'] for r in run('select shop_id from shop_taps')} == {'o-n1'}
    p = one(owner, listed)
    assert p['taps']['thisMonth'] == {'open': 1, 'code': 1, 'whatsapp': 1, 'directions': 0, 'phone': 0,
                                      'website': 1, 'social': 1}
    assert p['taps']['lastMonth']['open'] == 0


def test_a_shop_not_on_our_list_counts_under_its_own_id(client, owner):
    pid = make(owner)
    assert tap(client, pid, 'open') == 204 and tap(client, pid, 'directions') == 204
    assert one(owner, pid)['taps']['thisMonth']['directions'] == 1


def test_overview_reminders(client, owner, clock):
    apply(client)
    make(owner)
    get = lambda: owner('/overview').json()['rakan']  # noqa: E731
    assert get() == {'waiting': 1, 'changes': 0, 'branches': 0, 'requests': 0, 'certificates': 0,
                     'endingSoon': 0, 'priceChecks': 0}
    clock['day'] = date(2027, 4, 1)
    assert get() == {'waiting': 1, 'changes': 0, 'branches': 0, 'requests': 0, 'certificates': 0,
                     'endingSoon': 1, 'priceChecks': 1}


ROUTES = [('GET', '/applications'), ('GET', '/partners'), ('POST', '/partners'),
          *(('POST', f'/applications/x/{a}') for a in ('status', 'approve', 'delete')),
          *(('POST', f'/partners/x/{a}') for a in (
              'details', 'draft', 'photos', 'publish', 'hide', 'end', 'term', 'delete'))]


@pytest.mark.parametrize('method,path', ROUTES)
def test_owner_routes_are_closed(client, owner, method, path):
    owner.client.cookies.clear()
    r = owner.client.request(method, '/admin-api' + path, headers=H, json={})
    assert r.status_code == 401


@pytest.mark.parametrize('path', [p for m, p in ROUTES if m == 'POST'])
def test_owner_writes_need_the_header(owner, path):
    assert owner.client.post('/admin-api' + path, json={}).status_code == 403


def test_unavailable_until_the_migration_has_run(client, owner):
    run('alter table partners rename to partners_away')
    run('alter table partner_applications rename to applications_away')
    try:
        assert client.get('/api/partners').status_code == 503
        assert apply(client).status_code == 503
        assert owner('/applications').status_code == 503 and owner('/partners').status_code == 503
        assert owner('/overview').json()['rakan'] is None
        assert tap(client, 'o-n1', 'phone') == 204 and tap(client, 'o-n1', 'open') == 204
    finally:
        run('alter table partners_away rename to partners')
        run('alter table applications_away rename to partner_applications')
