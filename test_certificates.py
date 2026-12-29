"""SSM certificates of partner shops: upload, check, dates, reminders, deletion.
Run through dev/test-local.sh, never against production. The bucket is fake."""
import io
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import H, clean, client, close_pool, env, password_hash  # noqa: F401
from test_photos import bucket_env, jpeg, run, store  # noqa: F401
from test_rakan import (CHECKS, CONTENT, DETAILS, apply, approve, cards, clock, fresh, make,  # noqa: F401
                        one, owner, waiting)
from test_rakan_login import R, Browser, fresh_login, join, open_requests  # noqa: F401
from test_rakan_no_shop import REACH, ROAMING, apply as apply_roaming, take
import bot_notices
import photo_store
import rakan_certificates as certificates
import rakan_partners as partners

SQL = 'migrations/2026-12-28_ssm_certificate.sql'
DAY = date(2027, 1, 10)  # what the clock fixture says
SEEN = {'matches': True, 'expiresOn': '2028-01-10'}


def new(owner, publish=False, certificate=None, **kw):  # noqa: F811
    """A shop with a whole page; without a certificate unless one is given."""
    return make(owner, publish=publish, certificate=certificate, **kw)


def paper(width=1400, height=2000):
    return jpeg(width, height)


def send(b, data=None):
    return b.post('/certificate', content=paper() if data is None else data)


def shown(owner, pid):  # noqa: F811
    r = owner(f'/partners/{pid}/certificate')
    assert r.status_code == 200, r.text
    return r.json()


def act(owner, pid, what, **body):  # noqa: F811
    return owner(f'/partners/{pid}/certificate/{what}', body)


def verify(owner, pid, **kw):  # noqa: F811
    return act(owner, pid, 'verify', **{'file': shown(owner, pid)['id'], **SEEN, **kw})


def refuse(owner, pid, reason='blurry'):  # noqa: F811
    return act(owner, pid, 'reject', file=shown(owner, pid)['id'], reason=reason)


def publish(owner, pid):  # noqa: F811
    return owner(f'/partners/{pid}/publish', {'rev': one(owner, pid)['rev']})


@pytest.fixture
def shop(owner, store, clock):  # noqa: F811
    """Not live yet, with a photo, logged in, no certificate."""
    pid = new(owner)
    b = join(owner, pid)
    assert b.post('/photos?label=front', content=jpeg(400, 300)).status_code == 201
    b.pid = pid
    store.files.clear()
    return b


@pytest.fixture
def live(owner, store, clock):  # noqa: F811
    """Live since before certificates were asked for."""
    pid = new(owner, publish=True, certificate=SEEN)
    run('update partners set cert_checked_on = null, cert_expires_on = null where id = %s', pid)
    b = join(owner, pid)
    b.pid = pid
    return b


# ------------------------------------------------------------- the states ---
def row(checked=None, expires=None, asked=None, reason=None):
    return {'cert_checked_on': checked, 'cert_expires_on': expires, 'cert_asked_on': asked,
            'cert_reason': reason, 'cert_wait_until': None}


FILE = {'id': 'f'}
LAST = date(2026, 1, 10)


@pytest.mark.parametrize('r,file,state,due', [
    (row(), None, 'none', 'none'), (row(), FILE, 'waiting', 'none'),
    (row(reason='blurry'), None, 'rejected', 'none'),
    (row(reason='blurry'), FILE, 'waiting', 'none'),
    (row(LAST, DAY + timedelta(31)), None, 'valid', 'valid'),
    (row(LAST, DAY + timedelta(30)), None, 'soon', 'soon'),
    (row(LAST, DAY + timedelta(1)), None, 'soon', 'soon'),
    (row(LAST, DAY), None, 'expired', 'expired'),
    (row(LAST, DAY - timedelta(400)), None, 'expired', 'expired'),
    (row(LAST, DAY), FILE, 'waiting', 'expired'),
    (row(LAST, DAY + timedelta(90), reason='ic'), None, 'rejected', 'valid'),
    (row(LAST, DAY + timedelta(90), asked=DAY), None, 'asked', 'asked'),
    (row(LAST, DAY, asked=DAY), None, 'expired', 'expired'),  # the worse of the two
    (row(asked=DAY), None, 'none', 'none'),
    # No expiry date: asked again after 12 months.
    (row(date(2026, 1, 11)), None, 'valid', 'valid'),
    (row(date(2026, 1, 10)), None, 'asked', 'asked'),
])
def test_states(r, file, state, due):
    out = certificates.look(r, file, DAY)
    assert (out['state'], out['due']) == (state, due)


@pytest.mark.parametrize('r,ok', [
    (row(), False), (row(LAST, DAY), False), (row(LAST, DAY + timedelta(1)), True),
    (row(date(2024, 1, 1)), True), (row(LAST, DAY + timedelta(9), asked=DAY, reason='ic'), True)])
def test_what_may_be_published(r, ok):
    assert certificates.ok(r, DAY) is ok


# ---------------------------------------------------------- a new shop ------
def test_a_new_shop_sends_a_certificate_and_goes_live(shop, owner, client, store):  # noqa: F811
    page = shop.page()
    assert page['certificate'] == {'state': 'none', 'due': 'none', 'reason': None,
                                   'checkedOn': None, 'expiresOn': None}
    assert page['missing'] == ['certificate']
    r = shop.draft({'name': 'Kedai B'})
    assert (r.status_code, r.json()['detail']) == (422, {'missing': ['certificate']})
    assert one(owner, shop.pid)['missing'] == ['certificate']
    r = publish(owner, shop.pid)
    assert (r.status_code, r.json()['detail']) == (422, {'missing': ['certificate']})

    assert send(shop).status_code == 201
    page = shop.page()
    assert page['certificate']['state'] == 'waiting' and page['missing'] == []
    assert shop.draft({'name': 'Kedai B'}).status_code == 200  # it does not wait for the check
    assert publish(owner, shop.pid).status_code == 422  # the owner does

    p = one(owner, shop.pid)['certificate']
    assert p['state'] == 'waiting' and p['sentAt'] and p['file'] == shown(owner, shop.pid)['id']
    assert f"certificates/{p['file']}.webp" in shown(owner, shop.pid)['url']
    assert verify(owner, shop.pid).status_code == 200
    assert store.files == {} and run('select 1 from partner_certificates') == []
    assert shop.page()['certificate'] == {'state': 'valid', 'due': 'valid', 'reason': None,
                                          'checkedOn': '2027-01-10', 'expiresOn': '2028-01-10'}
    assert publish(owner, shop.pid).status_code == 200 and cards(client)[0]['name'] == 'Kedai B'


def test_the_picture_is_drawn_again_and_stays_readable(shop, owner, store):  # noqa: F811
    assert send(shop, jpeg(1414, 5000)).status_code == 201  # two pages, one under the other
    [(name, data)] = store.files.items()
    with Image.open(io.BytesIO(data)) as picture:
        assert picture.format == 'WEBP' and picture.size == (1131, 4000)
    assert name.startswith('certificates/')


def test_only_pictures(shop, store):
    for bad in (b'%PDF-1.7 not a picture', b'', b'<svg/>'):
        assert send(shop, bad).status_code == 422
    assert send(shop, b'\xff\xd8' + b'0' * 3_000_000).status_code == 413
    assert store.files == {} and shop.page()['certificate']['state'] == 'none'


def test_upload_needs_the_shops_own_login(shop, owner):  # noqa: F811
    assert Browser().post('/certificate', content=paper()).status_code == 401
    assert shop.post('/certificate', content=paper(), headers={}).status_code == 403
    owner(f'/partners/{shop.pid}/end', {})
    r = send(shop)
    assert (r.status_code, r.json()['detail']) == (409, 'ended')


def test_upload_limit(shop):
    assert [send(shop).status_code for _ in range(6)] == [201] * 5 + [429]


def test_photos_off(shop, monkeypatch):
    for name in photo_store.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    assert send(shop).status_code == 503


def test_the_shop_never_gets_a_link_or_the_files_name(shop, owner):  # noqa: F811
    send(shop)
    text = shop.me().text
    assert shown(owner, shop.pid)['id'] not in text and 'certificates/' not in text
    assert shop.http.get(f'/admin-api/partners/{shop.pid}/certificate').status_code == 401


# --------------------------------------------------- replace, reject, undo ---
def test_replacing_keeps_one_file(shop, owner, store):  # noqa: F811
    send(shop)
    old = shown(owner, shop.pid)['id']
    send(shop)
    assert len(store.files) == 1 and shown(owner, shop.pid)['id'] != old
    # The owner was still looking at the first one.
    for what, body in (('verify', SEEN), ('reject', {'reason': 'ic'})):
        r = act(owner, shop.pid, what, file=old, **body)
        assert (r.status_code, r.json()['detail']) == (409, 'replaced')
    assert shop.page()['certificate']['state'] == 'waiting' and len(store.files) == 1


@pytest.mark.parametrize('reason', ['blurry', 'expired', 'mismatch', 'ic', 'other'])
def test_reject_then_send_again(shop, owner, store, reason):  # noqa: F811
    send(shop)
    assert refuse(owner, shop.pid, reason).status_code == 200 and store.files == {}
    page = shop.page()
    assert (page['certificate']['state'], page['certificate']['reason']) == ('rejected', reason)
    assert page['missing'] == ['certificate']
    assert owner(f'/partners/{shop.pid}/certificate').status_code == 404
    send(shop)
    assert shop.page()['certificate']['reason'] is None


def test_a_refused_new_file_keeps_the_old_check(shop, owner, client):  # noqa: F811
    act(owner, shop.pid, 'seen', **SEEN)
    send(shop)
    refuse(owner, shop.pid, 'ic')
    got = shop.page()
    assert (got['certificate']['state'], got['certificate']['due'], got['missing']) == (
        'rejected', 'valid', [])
    assert publish(owner, shop.pid).status_code == 200


def test_owner_forms(shop, owner):  # noqa: F811
    send(shop)
    for bad in ({'matches': False}, {'expiresOn': '2027-01-10'}, {'expiresOn': '2026-12-31'},
                {'expiresOn': '2072-01-01'}, {'expiresOn': 'x'}):
        assert verify(owner, shop.pid, **bad).status_code == 422, bad
    assert act(owner, shop.pid, 'verify', file=shown(owner, shop.pid)['id'],
               matches=True).status_code == 422  # no date is said, not left out
    assert refuse(owner, shop.pid, 'unchecked').status_code == 422  # only the tidy-up says this
    assert act(owner, 'rk-' + '0' * 12, 'ask').status_code == 404
    assert verify(owner, shop.pid, expiresOn='2027-01-11').status_code == 200
    r = act(owner, shop.pid, 'verify', file='x', **SEEN)
    assert r.status_code == 404  # nothing waits any more


def test_the_log_says_what_was_done(shop, owner):  # noqa: F811
    send(shop)
    refuse(owner, shop.pid, 'blurry')
    send(shop)
    verify(owner, shop.pid, expiresOn=None)
    act(owner, shop.pid, 'ask')
    act(owner, shop.pid, 'seen', **SEEN)
    assert [(r['action'], r['detail']) for r in run(
        "select action, detail from admin_log where action like 'certificate-%%' order by id")] == [
        ('certificate-reject', 'blurry'), ('certificate-verify', 'no expiry date'),
        ('certificate-ask', ''), ('certificate-seen', 'until 2028-01-10')]


# ------------------------------------------------------------- a live card ---
def test_a_live_card_stays_live_in_every_state(live, owner, client):  # noqa: F811
    def still():
        return len(cards(client)) == 1 and live.page()['state'] == 'live'
    assert live.page()['certificate']['state'] == 'none' and still()
    assert 'certificate' not in one(owner, live.pid)['missing'] + live.page()['missing']
    # Its changes are not blocked either.
    live.post('/photos?label=front', content=jpeg(400, 300))
    assert live.draft({'name': 'Kedai C'}).status_code == 200
    assert publish(owner, live.pid).status_code == 200 and cards(client)[0]['name'] == 'Kedai C'
    send(live)
    assert still()
    refuse(owner, live.pid)
    assert still()
    act(owner, live.pid, 'ask')
    assert still()
    run('update partners set cert_checked_on = %s, cert_expires_on = %s where id = %s',
        LAST, DAY, live.pid)
    assert live.page()['certificate']['state'] == 'expired' and still()
    partners.housekeeping()
    assert still()


def test_a_card_taken_off_needs_a_certificate_to_come_back(live, owner, client):  # noqa: F811
    owner(f'/partners/{live.pid}/hide', {})
    assert publish(owner, live.pid).json()['detail'] == {'missing': ['certificate']}
    assert act(owner, live.pid, 'seen', matches=True, expiresOn=None).status_code == 200
    assert publish(owner, live.pid).status_code == 200 and len(cards(client)) == 1


def test_an_ended_shop_comes_back_with_a_certificate(live, owner, client):  # noqa: F811
    owner(f'/partners/{live.pid}/end', {})
    assert publish(owner, live.pid).json()['detail'] == {'missing': ['certificate']}
    act(owner, live.pid, 'seen', **SEEN)
    assert publish(owner, live.pid).status_code == 200


def test_expired_waits_for_the_owner(live, owner, clock):  # noqa: F811
    act(owner, live.pid, 'seen', matches=True, expiresOn='2027-02-10')

    def look():
        return one(owner, live.pid)['certificate']
    assert not look()['late']
    assert act(owner, live.pid, 'wait').status_code == 409  # not expired
    clock['day'] = date(2027, 2, 9)
    assert (look()['state'], look()['late']) == ('soon', False)
    clock['day'] = date(2027, 2, 10)
    assert (look()['state'], look()['late']) == ('expired', True)
    assert act(owner, live.pid, 'wait').json() == {'until': '2027-02-24'}
    assert (look()['late'], look()['waitUntil']) == (False, '2027-02-24')
    clock['day'] = date(2027, 2, 24)
    assert look()['late']
    send(live)
    assert not look()['late']  # it has the other card
    refuse(owner, live.pid)
    assert (look()['state'], look()['late']) == ('rejected', True)
    owner(f'/partners/{live.pid}/hide', {})
    assert not look()['late']  # nothing left to decide


def test_asking_again(live, owner, client):  # noqa: F811
    act(owner, live.pid, 'seen', **SEEN)
    assert act(owner, live.pid, 'ask').status_code == 200
    assert live.page()['certificate']['state'] == 'asked' and len(cards(client)) == 1
    assert one(owner, live.pid)['certificate']['askedOn'] == '2027-01-10'
    send(live)
    refuse(owner, live.pid)
    act(owner, live.pid, 'ask')
    assert live.page()['certificate']['state'] == 'asked'  # a new question, no old reason
    send(live)
    verify(owner, live.pid, expiresOn='2030-01-01')
    got = one(owner, live.pid)['certificate']
    assert (got['state'], got['askedOn'], got['expiresOn']) == ('valid', None, '2030-01-01')


def test_seen_drops_a_file_that_waits(live, owner, store):  # noqa: F811
    send(live)
    act(owner, live.pid, 'seen', **SEEN)
    assert store.files == {} and live.page()['certificate']['state'] == 'valid'


def test_a_new_ssm_number_needs_a_new_check(live, owner, client):  # noqa: F811
    act(owner, live.pid, 'seen', **SEEN)
    details = {**DETAILS, 'notes': 'lain'}
    owner(f'/partners/{live.pid}/details', details)
    assert live.page()['certificate']['state'] == 'valid'
    owner(f'/partners/{live.pid}/details', {**details, 'ssm': '202601099999'})
    assert live.page()['certificate']['state'] == 'none' and len(cards(client)) == 1


# --------------------------------------------------- shops without premises ---
def test_no_premises_checks_the_address_once(client, owner, store, clock):  # noqa: F811
    apply_roaming(client)
    # Approved without the address, which only the certificate shows.
    pid = take(owner, waiting(owner)[0]['id'], addressChecked=False).json()['id']
    assert one(owner, pid)['addressCheckedOn'] is None
    b = join(owner, pid)
    send(b)
    assert verify(owner, pid).status_code == 422
    assert verify(owner, pid, addressChecked=True).status_code == 200
    assert one(owner, pid)['addressCheckedOn'] == '2027-01-10'


def test_a_shop_with_premises_still_needs_its_address_checked(client, owner):  # noqa: F811
    apply(client)
    assert approve(owner, waiting(owner)[0]['id'], addressChecked=False).status_code == 422
    assert owner('/partners', {**DETAILS, 'ssmChecked': True, 'agreedOn': '2026-12-24'}
                 ).status_code == 422


def test_the_owner_adds_a_shop(owner, clock):  # noqa: F811
    def add(details, **kw):
        return owner('/partners', {**details, 'ssmChecked': True, 'agreedOn': '2026-12-24', **kw})
    seen = one(owner, add(DETAILS, addressChecked=True, certificate=SEEN).json()['id'])
    assert (seen['certificate']['state'], seen['certificate']['expiresOn']) == ('valid', '2028-01-10')
    later = one(owner, add(DETAILS, addressChecked=True).json()['id'])
    assert later['certificate']['state'] == 'none'
    # Without premises the address goes with the certificate.
    r = add(ROAMING)
    assert r.status_code == 201 and one(owner, r.json()['id'])['addressCheckedOn'] is None
    assert add(ROAMING, certificate=SEEN).status_code == 422
    r = add(ROAMING, certificate=SEEN, addressChecked=True)
    assert one(owner, r.json()['id'])['addressCheckedOn'] == '2027-01-10'


def test_a_new_number_without_premises_forgets_the_address(owner, clock):  # noqa: F811
    pid = owner('/partners', {**ROAMING, 'ssmChecked': True, 'agreedOn': '2026-12-24',
                              'addressChecked': True, 'certificate': SEEN}).json()['id']
    assert owner(f'/partners/{pid}/details', {**ROAMING, 'ssm': '202601099999'}).status_code == 200
    assert one(owner, pid)['addressCheckedOn'] is None


def test_closing_the_premises_with_a_new_certificate(live, owner, client):  # noqa: F811
    act(owner, live.pid, 'seen', **SEEN)
    live.post('/requests', {'kind': 'address', 'area': 'Kajang', 'reach': REACH})
    act(owner, live.pid, 'ask')
    send(live)
    verify(owner, live.pid)
    r = owner(f'/requests/{open_requests(owner)[0]["id"]}',
              {'status': 'done', 'position': {'place': 'Kajang', 'campuses': ['ukm']}})
    assert r.status_code == 200 and cards(client)[0]['lat'] is None


# ---------------------------------------------------------------- deletion ---
def files():
    return run('select gone from partner_certificates')


def test_a_file_nobody_checked_goes_after_30_days(shop, owner, store, clock):  # noqa: F811
    send(shop)
    run("update partner_certificates set created_at = '2027-01-10 04:00+00'")
    clock['day'] = date(2027, 2, 8)
    partners.housekeeping()
    assert len(store.files) == 1
    clock['day'] = date(2027, 2, 9)
    partners.housekeeping()
    assert store.files == {} and files() == []
    page = shop.page()
    assert (page['certificate']['state'], page['certificate']['reason']) == ('rejected', 'unchecked')
    assert page['missing'] == ['certificate']


def test_bucket_down(shop, owner, store):  # noqa: F811
    send(shop)
    store.down = True
    assert refuse(owner, shop.pid).status_code == 200  # the decision counts
    assert owner(f'/partners/{shop.pid}/certificate').status_code == 404  # and nobody opens it
    assert files() == [{'gone': True}] and len(store.files) == 1
    assert send(shop).status_code == 503
    store.down = False
    partners.housekeeping()
    assert store.files == {} and files() == []


def test_ending_and_deleting(live, owner, store):  # noqa: F811
    send(live)
    store.down = True
    owner(f'/partners/{live.pid}/end', {})
    assert files() == [{'gone': True}]
    assert owner(f'/partners/{live.pid}/delete', {}).status_code == 503
    store.down = False
    assert owner(f'/partners/{live.pid}/delete', {}).status_code == 200
    assert store.files == {} and files() == []


def test_a_failed_save_leaves_no_file(shop, owner, store, monkeypatch):  # noqa: F811
    def ends(*args):
        put(*args)
        owner(f'/partners/{shop.pid}/end', {})  # while the picture was on its way
    put = photo_store.put
    monkeypatch.setattr(photo_store, 'put', ends)
    assert send(shop).status_code == 409
    assert store.files == {} and files() == []


def test_two_shops_do_not_touch_each_other(shop, owner, store):  # noqa: F811
    other = join(owner, new(owner, contactPhone='012-222 2222'))
    send(shop)
    send(other)
    assert len(store.files) == 2
    refuse(owner, shop.pid)
    assert len(store.files) == 1 and other.page()['certificate']['state'] == 'waiting'
    r = act(owner, shop.pid, 'verify', file=next(iter(store.files)).split('/')[1][:32], **SEEN)
    assert r.status_code == 404


# ------------------------------------------------------ the owner's reminders ---
@pytest.fixture
def notices(client, env, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bot_notices, 'now', lambda: datetime(
        clock['day'].year, clock['day'].month, clock['day'].day, 4, tzinfo=timezone.utc))

    def get(kind='cert'):
        out = bot_notices.current()
        return ([(n['id'], n['text'].split(' Buka admin')[0]) for n in out['notices']
                 if n['id'].startswith(kind)], out['waiting'])
    return get


def test_notices_of_a_live_shop(live, owner, clock, notices):  # noqa: F811
    name, pid = 'Kedai Komputer Contoh', live.pid
    assert notices() == ([], None)  # never checked: the shop's page asks, not OpenBot
    act(owner, pid, 'seen', matches=True, expiresOn='2027-03-23')
    clock['day'] = date(2027, 2, 20)
    assert notices()[0] == []
    clock['day'] = date(2027, 2, 21)
    assert notices() == ([(f'cert-soon:{pid}:2027-03-23',
                           f'Sijil SSM {name} luput pada 23 Mac 2027.')], None)
    clock['day'] = date(2027, 3, 23)
    expired = (f'cert-expired:{pid}:2027-03-23',
               f'Sijil SSM {name} sudah luput pada 23 Mac 2027. Kad masih dipaparkan.')
    assert notices() == ([expired], '1 sijil SSM sudah luput')
    clock['day'] = date(2027, 4, 5)
    assert notices()[0] == [expired]
    clock['day'] = date(2027, 4, 6)
    late = f'{name} belum hantar sijil SSM baharu. Kad masih dipaparkan.'
    assert notices()[0] == [expired, (f'cert-late:{pid}:2027-04-06', late)]
    act(owner, pid, 'wait')
    assert notices() == ([expired], None)  # the owner gave time
    clock['day'] = date(2027, 4, 9)  # the free months end on 10 April
    run("update partners set cert_wait_until = '2027-04-09'")
    assert notices()[0] == [expired, (f'cert-late:{pid}:2027-04-09', late)]
    send(live)
    [(id_, text)], waiting_line = notices()
    assert id_ == f"cert:{shown(owner, pid)['id']}"
    assert text == f'{name} hantar sijil SSM untuk disemak.'
    assert waiting_line == '1 sijil SSM untuk disemak'


def test_notice_when_there_is_no_expiry_date(live, owner, clock, notices):  # noqa: F811
    act(owner, live.pid, 'seen', matches=True, expiresOn=None)
    run("update partners set ends_on = '2029-01-01'")
    clock['day'] = date(2028, 1, 9)
    assert notices()[0] == []
    clock['day'] = date(2028, 1, 10)
    assert notices()[0] == [(f'cert-again:{live.pid}:2027-01-10',
                             'Sijil SSM Kedai Komputer Contoh perlu disemak semula.')]


def test_notices_of_a_shop_that_is_not_live(shop, owner, clock, notices):  # noqa: F811
    send(shop)
    assert [i.split(':')[0] for i, _ in notices()[0]] == ['cert']
    verify(owner, shop.pid, expiresOn='2027-01-20')
    assert notices()[0] == []
    clock['day'] = date(2027, 3, 1)
    assert notices() == ([], None)


def test_overview_counts(live, owner, clock):  # noqa: F811
    def count():
        return owner('/overview').json()['rakan']['certificates']
    assert count() == 0
    send(live)
    assert count() == 1
    verify(owner, live.pid, expiresOn='2027-01-11')
    assert count() == 0
    clock['day'] = date(2027, 1, 11)
    assert count() == 1


# ------------------------------------------------------- before the SQL runs ---
def test_nothing_changes_before_the_migration(owner, client, store):  # noqa: F811
    pid = new(owner, publish=False)
    draft = new(owner)
    b = join(owner, pid)
    run('drop table partner_certificates')
    run('alter table partners drop cert_checked_on, drop cert_expires_on, drop cert_asked_on, '
        'drop cert_wait_until, drop cert_reason')
    run('alter table partners alter address_checked_on set not null')
    try:
        assert publish(owner, pid).status_code == 200 and len(cards(client)) == 1
        assert b.page()['certificate'] is None and one(owner, pid)['certificate'] is None
        assert b.page()['missing'] == ['photos']
        assert owner(f'/partners/{pid}/details', DETAILS).status_code == 200
        assert owner(f'/partners/{draft}/end', {}).status_code == 200
        assert owner(f'/partners/{draft}/delete', {}).status_code == 200
        partners.housekeeping()
        assert owner('/overview').json()['rakan']['certificates'] == 0
        assert bot_notices.current()['notices'] is not None
        # What needs the new columns says so.
        assert send(b).status_code == 503 and store.files == {}
        assert act(owner, pid, 'ask').status_code == 503
        assert owner(f'/partners/{pid}/certificate').status_code == 503
    finally:
        # Twice is safe. The later ones follow, or the log keeps this one's shorter list.
        for sql in [p for p in sorted(Path('migrations').glob('*.sql')) if str(p) >= SQL] * 2:
            run(sql.read_text())
    assert b.page()['certificate']['state'] == 'none' and len(cards(client)) == 1


def test_the_database_refuses_half_a_check(owner):  # noqa: F811
    import psycopg
    pid = new(owner)
    for bad in ("cert_expires_on = '2030-01-01'", "cert_reason = 'x'", 'address_checked_on = null',
                "cert_checked_on = '2027-01-02', cert_expires_on = '2027-01-02'"):
        with pytest.raises(psycopg.errors.CheckViolation):
            run(f'update partners set {bad} where id = %s', pid)


@pytest.mark.parametrize('method,path', [
    ('GET', '/partners/x/certificate'), *(('POST', f'/partners/x/certificate/{a}') for a in (
        'verify', 'reject', 'ask', 'seen', 'wait'))])
def test_owner_routes_are_closed(owner, method, path):  # noqa: F811
    if method == 'POST':
        assert owner.client.post('/admin-api' + path, json={}).status_code == 403
    owner.client.cookies.clear()
    assert owner.client.request(method, '/admin-api' + path, headers=H, json={}).status_code == 401
