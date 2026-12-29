"""The bell of partner shops: what a shop is told, and the owner's messages.
Run through dev/test-local.sh, never against production."""
import secrets
from datetime import date, timedelta
from pathlib import Path

import pytest

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import H, clean, client, close_pool, env, password_hash  # noqa: F401
from test_certificates import SEEN, act, live, new, publish, refuse, send, shop, verify  # noqa: F401
from test_photos import bucket_env, jpeg, run, store  # noqa: F401
from test_rakan import CONTENT, DETAILS, NO_DATE, UPTM, cards, clock, fresh, make, one, owner  # noqa: F401
from test_rakan_login import R, Browser, fresh_login, join, log_in, open_requests  # noqa: F401
from test_rakan_no_shop import REACH, roam
import rakan_notices as notices
import rakan_partners as partners

SQL = 'migrations/2026-12-29_shop_bell.sql'
DAY = date(2027, 1, 10)  # what the clock fixture says
MS = {'title': 'Cuti Tahun Baharu', 'text': 'Tetapkan tarikh tutup.\nTerima kasih.'}
EN = {'title': 'New Year holiday', 'text': 'Set your closing dates.'}


def bell(b):
    r = b.http.get('/rakan-api/notices')
    assert r.status_code == 200, r.text
    return r.json()['notices']


def told(b):
    """What the shop is told, newest first, without the ids and times."""
    return [{k: v for k, v in n.items() if k not in ('id', 'at', 'seen')} for n in bell(b)]


def see(b, ids=None):
    return b.post('/notices/seen', {'ids': [n['id'] for n in bell(b)] if ids is None else ids})


def write(owner, to=None, **kw):  # noqa: F811
    return owner('/messages', {'id': secrets.token_hex(16), 'to': to, 'ms': MS, **kw})


def sent(owner):  # noqa: F811
    return owner('/messages').json()


def term(owner, pid, ends, **kw):  # noqa: F811
    return owner(f'/partners/{pid}/term', {'plan': 'trial', 'amountRm': None, 'paidOn': None,
                                           'endsOn': str(ends), **kw})


def edit(owner, pid, **kw):  # noqa: F811
    p = one(owner, pid)
    return owner(f'/partners/{pid}/draft', {'rev': p['rev'], 'content': {**p['draft'], **kw}})


@pytest.fixture
def quiet(live, owner):  # noqa: F811
    """A live shop with a photo, logged in, with nothing to read."""
    assert live.post('/photos?label=front', content=jpeg(400, 300)).status_code == 201
    publish(owner, live.pid)
    run('delete from partner_notices')
    return live


# --------------------------------------------------------- what admin does ---
def test_going_live(shop, owner):  # noqa: F811
    assert told(shop) == []
    act(owner, shop.pid, 'seen', **SEEN)
    publish(owner, shop.pid)
    n = bell(shop)
    assert [x['kind'] for x in n] == ['live', 'cert']
    assert n[0]['seen'] is False and n[0]['at'].endswith('Z')


def test_changes_approved(quiet, owner):  # noqa: F811
    assert quiet.draft({'name': 'Kedai B', 'offer': None}).status_code == 200
    assert told(quiet) == []  # sending tells the shop nothing
    publish(owner, quiet.pid)
    assert told(quiet) == [{'kind': 'approved', 'parts': ['name', 'offer']}]


def test_links_approved_and_taken_off(quiet, owner):  # noqa: F811
    quiet.draft({'links': {'website': 'https://kedaicontoh.com.my'}})
    publish(owner, quiet.pid)
    assert told(quiet) == [{'kind': 'approved', 'parts': ['links']}]
    run('delete from partner_notices')
    quiet.draft({'links': {}}, send=False)
    assert told(quiet) == []  # the shop did that itself


def test_changes_by_the_owner(quiet, owner):  # noqa: F811
    edit(owner, quiet.pid, name='Kedai C')
    assert told(quiet) == []  # a saved draft is not public
    publish(owner, quiet.pid)
    assert told(quiet) == [{'kind': 'changed'}]
    run('delete from partner_notices')
    publish(owner, quiet.pid)  # nothing is different
    assert told(quiet) == []


def test_a_change_the_owner_put_back(quiet, owner):  # noqa: F811
    was = one(owner, quiet.pid)['live']['name']
    quiet.draft({'name': 'Kedai B'})
    edit(owner, quiet.pid, name=was)
    publish(owner, quiet.pid)
    assert told(quiet) == [{'kind': 'changed'}]  # not "approved": students see the old name


def test_rejected_and_undone(quiet, owner):  # noqa: F811
    quiet.draft({'name': 'Kedai B', 'offer': None})
    rev = one(owner, quiet.pid)['rev']

    def answer(reason):
        return owner(f'/partners/{quiet.pid}/reject', {'rev': rev, 'reason': reason})
    assert answer('Nama tidak sama.').status_code == 200
    assert told(quiet) == [{'kind': 'rejected', 'parts': ['name', 'offer'], 'first': False,
                            'reason': 'Nama tidak sama.'}]
    see(quiet)
    assert answer(None).status_code == 200
    assert told(quiet) == []  # also when it was read
    answer('Lagi sekali.')
    assert told(quiet)[0]['reason'] == 'Lagi sekali.'


def test_rejected_before_going_live(shop, owner):  # noqa: F811
    send(shop)
    assert shop.draft({'name': 'Kedai B'}).status_code == 200
    owner(f'/partners/{shop.pid}/reject', {'rev': one(owner, shop.pid)['rev'], 'reason': 'Foto lain.'})
    assert told(shop) == [{'kind': 'rejected', 'parts': [], 'first': True, 'reason': 'Foto lain.'}]


def test_taken_off_the_site(quiet, owner):  # noqa: F811
    for _ in range(2):  # the second time, it is off already
        assert owner(f'/partners/{quiet.pid}/hide', {}).status_code == 200
    assert told(quiet) == [{'kind': 'hidden'}]


def test_ending_says_nothing(quiet, owner):  # noqa: F811
    owner(f'/partners/{quiet.pid}/end', {})
    assert told(quiet) == []
    assert quiet.page()['state'] == 'ended'  # the page itself says so


@pytest.mark.parametrize('new,kinds', [
    ({'notes': 'lain', 'contactName': 'Lain'}, []), ({'address': '9, Jalan Lain'}, ['changed']),
    ({'lat': 3.13}, ['changed'])])
def test_details_the_owner_changes(quiet, owner, new, kinds):  # noqa: F811
    assert owner(f'/partners/{quiet.pid}/details', {**DETAILS, **new}).status_code == 200
    assert told(quiet) == [{'kind': k} for k in kinds]


def test_details_of_a_shop_that_is_not_live(shop, owner):  # noqa: F811
    owner(f'/partners/{shop.pid}/details', {**DETAILS, 'address': '9, Jalan Lain'})
    assert told(shop) == []
    pid = new(owner, contactPhone='017-777 7777', ssm='202601099999')
    owner(f'/partners/{pid}/details', {**DETAILS, 'ssm': '202601099999', 'contactPhone': '018-888 8888'})
    assert run('select 1 from partner_notices where partner_id = %s', pid) == []  # never logged in


def test_campuses_the_owner_changes(owner):  # noqa: F811
    pid = roam(owner)
    b = join(owner, pid)
    run('delete from partner_notices')
    body = {**{k: v for k, v in DETAILS.items() if k not in ('address', 'lat', 'lon')}, 'reach': REACH}
    owner(f'/partners/{pid}/details', body)
    assert told(b) == []
    owner(f'/partners/{pid}/details', {**body, 'reach': {**REACH, 'campuses': ['uptm']}})
    assert told(b) == [{'kind': 'changed'}]


# --------------------------------------------------------------- requests ---
def asked(b, owner, **body):  # noqa: F811
    assert b.post('/requests', body).status_code == 202
    return open_requests(owner)[0]['id']


def test_address(quiet, owner):  # noqa: F811
    rid = asked(quiet, owner, kind='address', address='9, Jalan Lain', **UPTM)
    assert told(quiet) == []
    assert owner(f'/requests/{rid}', {'status': 'done', 'position': {
        'place': 'Cheras, Kuala Lumpur', **UPTM}}).status_code == 200
    assert told(quiet) == [{'kind': 'address', 'reach': False, 'value': '9, Jalan Lain'}]


def test_service_area(owner, clock):  # noqa: F811
    b = join(owner, roam(owner))
    run('delete from partner_notices')
    ask = {'kind': 'address', 'reach': {**REACH, 'campuses': ['uptm']}, 'area': 'Kajang'}
    rid = asked(b, owner, **ask)
    owner(f'/requests/{rid}', {'status': 'done', 'position': {
        'place': 'Kajang, Selangor', 'campuses': ['uptm']}})
    assert told(b) == [{'kind': 'address', 'reach': True, 'value': 'Kajang, Selangor'}]
    rid = asked(b, owner, **ask)
    owner(f'/requests/{rid}', {'status': 'dismissed'})
    assert told(b)[0] == {'kind': 'addressNo', 'reach': True}


def new_number(owner, pid):  # noqa: F811
    return owner(f'/partners/{pid}/details', {**DETAILS, 'contactPhone': '018-888 8888'})


@pytest.mark.parametrize('whatsapp,card', [('019-999 9999', True), ('016-000 0000', False)])
def test_number(quiet, owner, whatsapp, card):  # noqa: F811
    edit(owner, quiet.pid, whatsapp=whatsapp)
    publish(owner, quiet.pid)
    run('delete from partner_notices')
    rid = asked(quiet, owner, kind='number', phone='018-888 8888')
    owner(f'/requests/{rid}', {'status': 'done'})
    assert told(quiet) == [{'kind': 'number', 'card': card}]


@pytest.mark.parametrize('whatsapp,card', [('019-999 9999', True), ('016-000 0000', False)])
def test_number_the_owner_changes(quiet, owner, whatsapp, card):  # noqa: F811
    edit(owner, quiet.pid, whatsapp=whatsapp)
    publish(owner, quiet.pid)
    run('delete from partner_notices')
    asked(quiet, owner, kind='number', phone='018-888 8888')
    assert new_number(owner, quiet.pid).status_code == 200
    assert told(quiet) == [{'kind': 'number', 'card': card}]  # once, though it also answers the request


def test_number_and_address_together(quiet, owner):  # noqa: F811
    owner(f'/partners/{quiet.pid}/details', {**DETAILS, 'address': '9, Jalan Lain', 'contactPhone': '018-888 8888'})
    assert [n['kind'] for n in told(quiet)] == ['number', 'changed']


@pytest.mark.parametrize('body,no', [
    ({'kind': 'address', 'address': '9, Jalan Lain'}, {'kind': 'addressNo', 'reach': False}),
    ({'kind': 'number', 'phone': '018-888 8888'}, {'kind': 'numberNo'}),
    ({'kind': 'continue'}, {'kind': 'continueNo'})])
def test_dismissed_and_undone(quiet, owner, body, no):  # noqa: F811
    rid = asked(quiet, owner, **body)
    for _ in range(2):
        owner(f'/requests/{rid}', {'status': 'dismissed'})
        assert told(quiet) == [no]
        assert owner(f'/requests/{rid}', {'status': 'open'}).status_code == 200
        assert told(quiet) == []


def test_requests_that_say_nothing(quiet, owner):  # noqa: F811
    rid = asked(quiet, owner, kind='continue')
    owner(f'/requests/{rid}', {'status': 'done'})
    for status in ('dismissed', 'done'):
        quiet.post('/forgot', {'phone': DETAILS['contactPhone']})
        rid = open_requests(owner)[0]['id']
        assert owner(f'/requests/{rid}', {'status': status}).status_code == 200
    assert told(quiet) == []


# ------------------------------------------------------------- the period ---
def test_the_period(quiet, owner):  # noqa: F811
    ends = date.fromisoformat(one(owner, quiet.pid)['endsOn'])
    term(owner, quiet.pid, ends, plan='paid', amountRm=30, paidOn='2027-01-10')
    assert told(quiet) == []  # the date is the same
    later = ends + timedelta(days=180)
    term(owner, quiet.pid, later)
    assert told(quiet) == [{'kind': 'term', 'on': str(later), 'earlier': False}]
    term(owner, quiet.pid, later - timedelta(days=9))
    assert told(quiet) == [{'kind': 'term', 'on': str(later - timedelta(days=9)), 'earlier': True}]


def test_the_period_of_a_shop_that_is_not_live(shop, owner):  # noqa: F811
    assert term(owner, shop.pid, DAY + timedelta(days=90)).status_code == 200
    assert told(shop) == []


@pytest.mark.parametrize('left,n', [(31, 0), (30, 1), (0, 1), (-1, 0)])
def test_the_period_ends_soon(quiet, owner, clock, left, n):  # noqa: F811
    ends = DAY + timedelta(days=left)
    run('update partners set ends_on = %s', ends)
    partners.housekeeping()
    see(quiet)
    if left != 31:
        clock['day'] += timedelta(days=1)
        partners.housekeeping()  # once is enough
    assert told(quiet) == [{'kind': 'ending', 'on': str(ends)}] * n


def test_nothing_ends_for_a_shop_that_is_not_live(quiet, owner, clock):  # noqa: F811
    run("update partners set cert_checked_on = '2026-02-01', cert_expires_on = '2027-02-01', "
        "ends_on = '2027-02-01'")
    owner(f'/partners/{quiet.pid}/hide', {})
    partners.housekeeping()
    assert [n['kind'] for n in told(quiet)] == ['hidden']


# -------------------------------------------------------- SSM certificate ---
def test_certificate_answers(shop, owner):  # noqa: F811
    send(shop)
    refuse(owner, shop.pid, 'ic')
    assert told(shop) == [{'kind': 'certNo', 'reason': 'ic'}]
    see(shop)
    send(shop)
    verify(owner, shop.pid)
    assert told(shop)[0] == {'kind': 'cert', 'on': '2028-01-10'}
    act(owner, shop.pid, 'seen', **NO_DATE)
    assert told(shop)[0] == {'kind': 'cert', 'on': None}
    see(shop)
    act(owner, shop.pid, 'ask')
    act(owner, shop.pid, 'ask')
    assert [n['kind'] for n in told(shop)] == ['certAsk', 'cert', 'cert', 'certNo']


def test_a_file_nobody_checked(shop, owner, clock):  # noqa: F811
    send(shop)
    run("update partner_certificates set created_at = '2027-01-10 04:00+00'")
    clock['day'] = date(2027, 2, 9)
    partners.housekeeping()
    assert told(shop) == [{'kind': 'certNo', 'reason': 'unchecked'}]


@pytest.mark.parametrize('left,file,n', [(31, 0, 0), (30, 0, 1), (1, 0, 1), (0, 0, 0), (30, 1, 0)])
def test_the_certificate_ends_soon(quiet, owner, clock, left, file, n):  # noqa: F811
    run("update partners set cert_checked_on = '2026-02-01', cert_expires_on = %s",
        DAY + timedelta(days=left))
    if file:
        send(quiet)
    partners.housekeeping()
    partners.housekeeping()
    assert told(quiet) == [{'kind': 'certSoon', 'on': str(DAY + timedelta(days=left))}] * n


# ------------------------------------------------- out of date, not opened ---
def test_a_newer_notice_takes_the_place_of_one_nobody_opened(quiet, owner):  # noqa: F811
    for name in ('Satu', 'Dua'):
        edit(owner, quiet.pid, name=name)
        publish(owner, quiet.pid)
    assert told(quiet) == [{'kind': 'changed'}]
    see(quiet)
    edit(owner, quiet.pid, name='Tiga')
    publish(owner, quiet.pid)
    assert [n['seen'] for n in bell(quiet)] == [False, True]  # what was read stays


def test_answers_clear_what_they_answer(quiet, owner):  # noqa: F811
    quiet.draft({'name': 'Kedai B'})
    owner(f'/partners/{quiet.pid}/reject', {'rev': one(owner, quiet.pid)['rev'], 'reason': 'Bukan.'})
    quiet.draft({'name': 'Kedai D'})
    publish(owner, quiet.pid)
    act(owner, quiet.pid, 'ask')
    send(quiet)
    verify(owner, quiet.pid)
    run("update partners set ends_on = '2027-01-20'")
    partners.housekeeping()
    assert told(quiet)[0] == {'kind': 'ending', 'on': '2027-01-20'}
    term(owner, quiet.pid, date(2027, 6, 20))
    assert [n['kind'] for n in told(quiet)] == ['term', 'cert', 'approved']


# --------------------------------------------------------------- the bell ---
def test_seen_on_every_device(quiet, owner):  # noqa: F811
    owner(f'/partners/{quiet.pid}/hide', {})
    other = log_in()[0]
    first = bell(quiet)[0]['id']
    act(owner, quiet.pid, 'ask')
    assert see(quiet, [first]).status_code == 204
    assert [(n['kind'], n['seen']) for n in bell(other)] == [('certAsk', False), ('hidden', True)]
    at = run('select seen_at from partner_notices where id = %s', first)
    see(quiet)
    assert run('select seen_at from partner_notices where id = %s', first) == at  # the first time counts


def test_a_shop_sees_and_marks_only_its_own(quiet, owner):  # noqa: F811
    other = new(owner, publish=True, certificate=SEEN, contactPhone='017-777 7777', ssm='202601099999')
    b = join(owner, other)
    theirs = [n['id'] for n in bell(b)]
    assert theirs and told(quiet) == []
    assert see(quiet, theirs).status_code == 204  # says nothing about them
    assert [n['seen'] for n in bell(b)] == [False] * len(theirs)


def test_the_bell_needs_a_login(quiet):
    assert Browser().http.get('/rakan-api/notices').status_code == 401
    assert Browser().post('/notices/seen', {'ids': [1]}).status_code == 401
    assert quiet.post('/notices/seen', {'ids': []}, headers={}).status_code == 403
    assert quiet.post('/notices/seen', {'ids': [1, -1, 10 ** 30]}).status_code == 204
    for bad in ({'ids': ['x']}, {'ids': [1] * 101}, {}):
        assert quiet.post('/notices/seen', bad).status_code == 422


def test_at_most_100(quiet):
    run("insert into partner_notices (partner_id, kind) select %s, 'hidden' "
        'from generate_series(1, 101)', quiet.pid)
    n = bell(quiet)
    assert len(n) == 100 and n[0]['id'] > n[-1]['id']


def test_kept_for_90_days(quiet, owner):  # noqa: F811
    write(owner)
    owner(f'/partners/{quiet.pid}/hide', {})
    for days, n in ((90, 2), (91, 0)):
        for table in ('partner_notices', 'partner_messages'):
            run(f"update {table} set created_at = timestamptz '2027-01-10 12:00+08' - %s::int * "
                "interval '1 day'", days)
        partners.housekeeping()
        assert len(bell(quiet)) == n and len(sent(owner)) == n // 2


def test_an_action_that_fails_leaves_no_notice(quiet, owner, monkeypatch):  # noqa: F811
    edit(owner, quiet.pid, name='Kedai C')
    monkeypatch.setattr(partners, '_check_room', lambda *a: (_ for _ in ()).throw(partners.Full))
    assert publish(owner, quiet.pid).status_code == 409
    assert told(quiet) == []


# ------------------------------------------------- messages from the owner ---
def test_to_one_shop(shop, owner):  # noqa: F811
    r = write(owner, shop.pid, go='closing')  # also while it is being set up
    assert r.status_code == 201, r.text
    assert told(shop) == [{'kind': 'message', 'ms': MS, 'en': None, 'go': 'closing'}]
    m = sent(owner)
    assert m == [r.json()]
    assert {k: v for k, v in m[0].items() if k not in ('id', 'at')} == {
        'to': shop.pid, 'ms': MS, 'en': None, 'go': 'closing', 'sentTo': 1, 'readBy': 0, 'readAt': None}
    see(shop)
    assert sent(owner)[0]['readBy'] == 1 and sent(owner)[0]['readAt'].endswith('Z')


def test_to_all_live_shops(quiet, owner):  # noqa: F811
    second = join(owner, make(owner, contactPhone='017-777 7777', ssm='202601099999'))
    draft = join(owner, new(owner, contactPhone='016-666 6666', ssm='202601088888'))
    assert write(owner, en=EN).json()['sentTo'] == 2
    assert told(quiet) == [{'kind': 'message', 'ms': MS, 'en': EN, 'go': None}]
    assert told(second)[0]['kind'] == 'message' and told(draft) == []
    see(quiet)
    assert [(m['to'], m['readBy'], m['sentTo']) for m in sent(owner)] == [(None, 1, 2)]
    late = make(owner, contactPhone='015-5555 5555', ssm='202601077777')
    assert 'message' not in [n['kind'] for n in told(join(owner, late))]


def test_sending_twice(quiet, owner):  # noqa: F811
    body = {'id': 'a' * 32, 'to': None, 'ms': MS}
    first, again = owner('/messages', body), owner('/messages', body)
    assert (first.status_code, again.status_code, again.json()) == (201, 201, first.json())
    assert len(told(quiet)) == 1 and len(sent(owner)) == 1


def test_nobody_to_write_to(shop, owner):  # noqa: F811
    r = write(owner)
    assert (r.status_code, r.json()['detail']) == (409, 'no live shops')
    owner(f'/partners/{shop.pid}/end', {})
    r = write(owner, shop.pid)
    assert (r.status_code, r.json()['detail']) == (409, 'ended')
    assert write(owner, 'rk-000000000000').status_code == 404
    assert sent(owner) == []


@pytest.mark.parametrize('bad', [
    {'ms': {**MS, 'title': ' '}}, {'ms': {**MS, 'title': 'x' * 61}}, {'ms': {**MS, 'text': 'x' * 301}},
    {'ms': {'title': 'x'}}, {'ms': None}, {'en': {'title': 'x', 'text': ''}}, {'go': 'https://x.my'},
    {'go': 'card'}, {'id': 'x'}, {'more': 1}])
def test_messages_refused(quiet, owner, bad):  # noqa: F811
    assert write(owner, **bad).status_code == 422
    assert told(quiet) == []


def test_the_text_keeps_its_lines_and_nothing_else(quiet, owner):  # noqa: F811
    write(owner, ms={'title': ' <b>Hai</b>\n lagi ', 'text': ' Satu \r\n\r\n\r\n\r\nDua\u202e\u0007 '})
    assert told(quiet)[0]['ms'] == {'title': '<b>Hai</b> lagi', 'text': 'Satu\n\nDua'}


def test_deleting(quiet, owner):  # noqa: F811
    mid = write(owner).json()['id']
    see(quiet)
    owner(f'/partners/{quiet.pid}/hide', {})
    assert owner(f'/messages/{mid}/delete', {}).status_code == 200
    assert [n['kind'] for n in told(quiet)] == ['hidden'] and sent(owner) == []
    assert owner(f'/messages/{mid}/delete', {}).status_code == 404


def test_a_deleted_shop_takes_its_notices_along(quiet, owner):  # noqa: F811
    write(owner)
    write(owner, quiet.pid)
    owner(f'/partners/{quiet.pid}/end', {})
    assert owner(f'/partners/{quiet.pid}/delete', {}).status_code == 200
    assert run('select 1 from partner_notices') == []
    assert [m['to'] for m in sent(owner)] == [None]


def test_the_log_has_no_text(quiet, owner):  # noqa: F811
    one_shop = write(owner, quiet.pid).json()['id']
    everyone = write(owner).json()['id']
    owner(f'/messages/{everyone}/delete', {})
    log = [(x['action'], x['kind'], x['postId'], x['detail']) for x in owner('/log').json()[:3]]
    assert log == [('message-delete', 'message', everyone, ''),
                   ('message-send', 'message', everyone, 'to 1 shop'),
                   ('message-send', 'partner', quiet.pid, '')]
    owner(f'/messages/{one_shop}/delete', {})
    assert owner('/log').json()[0]['postId'] == quiet.pid


@pytest.mark.parametrize('method,path', [
    ('GET', '/messages'), ('POST', '/messages'), ('POST', '/messages/x/delete')])
def test_owner_routes_are_closed(owner, method, path):  # noqa: F811
    if method == 'POST':
        assert owner.client.post('/admin-api' + path, json={}).status_code == 403
    owner.client.cookies.clear()
    assert owner.client.request(method, '/admin-api' + path, headers=H, json={}).status_code == 401


# ------------------------------------------------------- before the SQL runs ---
def test_nothing_breaks_before_the_migration(quiet, owner, client):  # noqa: F811
    run('drop table partner_notices, partner_messages')
    notices._found = False
    try:
        edit(owner, quiet.pid, name='Kedai C')
        assert publish(owner, quiet.pid).status_code == 200
        assert cards(client)[0]['name'] == 'Kedai C'
        rid = asked(quiet, owner, kind='continue')
        for status in ('dismissed', 'open'):
            assert owner(f'/requests/{rid}', {'status': status}).status_code == 200
        assert act(owner, quiet.pid, 'ask').status_code == 200
        partners.housekeeping()
        assert quiet.page()['state'] == 'live'
        # What needs the tables says so.
        assert quiet.http.get('/rakan-api/notices').status_code == 503
        assert write(owner).status_code == 503 and owner('/messages').status_code == 503
    finally:
        sql = Path(SQL).read_text()
        run(sql)
        run(sql)  # twice is safe
    assert told(quiet) == []
    owner(f'/partners/{quiet.pid}/hide', {})
    assert told(quiet) == [{'kind': 'hidden'}]
