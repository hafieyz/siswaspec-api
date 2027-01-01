"""Laptop aid: what the bot may send, what the owner decides, what students get.
Run through dev/test-local.sh, never against production."""
import http.server
import json
import re
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import H, clean, client, close_pool, env, migrate_from, password_hash, signed_in  # noqa: F401
import aid_rules
import bot_notices
import db
import laptop_aid
import main
import rakan_rules as rules
import shop_taps

sys.path.insert(0, str(Path(__file__).parent / 'bot'))
import aid as bot_script  # noqa: E402

DAY = date(2027, 1, 10)
NEW = {'place': 'Sabah', 'name': {'ms': 'Bantuan Laptop Mahasiswa', 'en': 'Laptop aid for students'},
       'giver': 'Kerajaan Negeri Contoh', 'gives': 'voucher', 'amount': 3000, 'who': ['b40', 'native'],
       'note': {'ms': 'Bawa surat tawaran.', 'en': 'Bring your offer letter.'},
       'opens': '2027-01-05', 'closes': '2027-02-07', 'url': 'https://laptop.contoh.gov.my/mohon'}
QUOTE = 'Permohonan dibuka sehingga 7 Februari 2027.'


def run(sql, *args):
    with db.pool().connection() as conn:
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    def wipe():
        shop_taps._seen.clear()
        main.limiter.reset()
        run('truncate laptop_aids, aid_proposals, aid_reports, aid_taps, admin_aid_key, admin_bot_key')
    clock(monkeypatch, DAY)
    wipe()
    yield
    wipe()


def clock(monkeypatch, day, hour=12, minute=0):
    at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=rules.MYT)
    monkeypatch.setattr(rules, 'now', lambda: at)
    monkeypatch.setattr(bot_notices, 'now', lambda: at)


@pytest.fixture
def owner(client, env):  # noqa: F811
    signed_in(client, env)

    def call(path, body=None, want=None):
        r = (client.get('/admin-api' + path) if body is None else
             client.post('/admin-api' + path, json=body, headers=H))
        assert want is None or r.status_code == want, r.text
        return r
    return call


class Bot:
    def __init__(self, client, key):
        self.client, self.headers = client, {'Authorization': 'Bearer ' + key}

    def list(self):
        r = self.client.get('/bot-api/aid', headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()

    def send(self, want=201, quote=QUOTE, **kw):
        r = self.client.post('/bot-api/aid/proposals', headers=self.headers, json={'quote': quote, **kw})
        assert r.status_code == want, r.text
        return r.json()

    def new(self, want=201, **kw):
        return self.send(want, aid={**NEW, **kw})

    def change(self, aid, want=201, **kw):
        return self.send(want, aidId=aid, set=kw)

    def check(self, aid, result='same', want=200):
        r = self.client.post(f'/bot-api/aid/{aid}/check', headers=self.headers, json={'result': result})
        assert r.status_code == want, r.text
        return r


@pytest.fixture
def bot(owner, client):  # noqa: F811
    return Bot(client, owner('/aid-key', {}, 201).json()['key'])


def add(owner, **kw):
    return owner('/aid', {**NEW, **kw}, 201).json()['id']


def shown(client):  # noqa: F811
    r = client.get('/api/aid')
    assert r.status_code == 200
    return r.json()


def one(owner, aid):
    return next(a for a in owner('/aid').json()['aids'] if a['id'] == aid)


def waiting(owner):
    return owner('/aid').json()['waiting']


def approve(owner, p, want=200, **kw):
    return owner(f"/aid/proposals/{p['id']}/approve", {'rev': p['rev'], 'checked': False, **kw}, want)


# ------------------------------------------------------------- the details ---
def good(**kw):
    return aid_rules.AidIn.model_validate({**NEW, **kw})


def test_details_are_tidied():
    a = good(name={'ms': '  Skim\u202e  Laptop\n', 'en': ''}, note={'ms': '', 'en': ''}, who=['year1', 'b40']).kept()
    assert a['name'] == {'ms': 'Skim Laptop', 'en': 'Skim Laptop'}  # no English: the Malay one
    assert a['who'] == ['b40', 'year1'] and a['uni'] == ''  # always in the same order
    assert a['opens'] == '2027-01-05' and good(closes=None).kept()['closes'] is None
    assert good(opens=None).kept()['opens'] is None


@pytest.mark.parametrize('bad', [
    {'place': 'Singapura'}, {'place': 'uni'}, {'uni': 'Universiti Contoh'}, {'place': 'all'},  # native of no state
    {'name': {'ms': ' ', 'en': 'x'}}, {'name': {'ms': 'x' * 71, 'en': ''}}, {'giver': ''},
    {'gives': 'loan'}, {'amount': 0}, {'amount': 50_001}, {'who': ['rich']}, {'who': ['b40', 'b40']}, {'who': ['b40', 'b40m40']},
    {'note': {'ms': 'x' * 91, 'en': ''}}, {'note': {'ms': '', 'en': 'only in English'}},
    {'opens': '2027-02-08'}, {'opens': None, 'closes': None},  # announced without any date
    {'opens': '2019-01-01'}, {'closes': '2031-01-01'}, {'closes': 'soon'},
    {'url': 'http://contoh.gov.my'}, {'url': 'https://contoh'}, {'url': 'https://1.2.3.4/x'},
    {'url': 'https://me:pw@contoh.gov.my'}, {'url': 'https://contoh.gov.my:8443/'},
    {'url': "https://contoh.gov.my/'x"}, {'url': 'javascript:alert(1)'}, {'url': 'https://contoh.gov.my/a b'}, {'url': 'https://contoh.gov.my/"><x'},
    {'url': 'https://contoh.gov.my/' + 'a' * 400}, {'hidden': True}, {'checked': '2027-01-01'}])
def test_details_that_are_refused(bad):
    with pytest.raises(ValueError):
        good(**bad)


def test_addresses():
    for url in ('https://www.contoh.gov.my/index.php?option=com&id=3#borang', 'https://contoh.edu.my',
                'https://contoh.my/%20fail.pdf'):
        assert good(url=url).url == url
    assert good(url='https://Contoh.GOV.my/A').url == 'https://contoh.gov.my/A'
    ok = aid_rules.official
    assert ok('https://contoh.gov.my/x') and ok('https://hep.contoh.edu.my') and ok('https://gov.my/')
    assert not ok('https://contohgov.my') and not ok('https://contoh.gov.my.jahat.com/') \
        and not ok('https://jahat.com/contoh.gov.my') and not ok('https://contoh.com.my')


@pytest.mark.parametrize('opens,closes,day,want', [
    ('2027-01-10', None, DAY, 'open'), ('2027-01-11', None, DAY, 'soon'),
    (None, '2027-01-10', DAY, 'open'), (None, '2027-01-09', DAY, 'shut'),
    ('2027-01-01', '2027-01-09', DAY, 'shut')])
def test_open_or_not_comes_from_the_dates(opens, closes, day, want):
    assert aid_rules.state({'opens': opens, 'closes': closes}, day) == want


def test_it_closes_at_midnight_in_malaysia(owner, monkeypatch):
    aid = add(owner)
    clock(monkeypatch, date(2027, 2, 7), 23, 59)
    assert one(owner, aid)['state'] == 'open'
    clock(monkeypatch, date(2027, 2, 8), 0, 0)
    assert one(owner, aid)['state'] == 'shut'


# --------------------------------------------------------------- the owner ---
def test_the_owner_adds_changes_and_hides(owner, client):
    aid = add(owner)
    assert shown(client) == [{'id': aid, **NEW, 'uni': '', 'who': ['native', 'b40'], 'checked': '2027-01-10', 'linkBad': False}]
    mine = one(owner, aid)
    assert mine['official'] and mine['taps'] == {'page': 0, 'whatsapp': 0} and mine['reports'] == 0
    owner(f'/aid/{aid}', {'rev': mine['rev'], 'aid': {**NEW, 'closes': None}}, 200)
    assert shown(client)[0]['closes'] is None
    owner(f'/aid/{aid}', {'rev': mine['rev'], 'aid': NEW}, 409)  # from an older page
    owner(f'/aid/{aid}/hide', {}, 200)
    assert shown(client) == [] and one(owner, aid)['hidden']
    owner(f'/aid/{aid}/show', {}, 200)
    assert len(shown(client)) == 1
    owner('/aid/aid-000000000000/hide', {}, 404)
    owner('/aid', {**NEW, 'closes': '2027-01-01'}, 422)
    done = [x['action'] for x in owner('/log').json()]
    assert done[:4] == ['aid-show', 'aid-hide', 'aid-save', 'aid-add']


def test_gone_two_years_after_it_closed(owner, client, monkeypatch):
    aid = add(owner)
    clock(monkeypatch, date(2029, 2, 7))
    assert len(shown(client)) == 1
    clock(monkeypatch, date(2029, 2, 8))
    assert shown(client) == [] and one(owner, aid)  # the owner still has it


def test_the_owner_s_routes_are_closed(client, env):  # noqa: F811
    aid = '/aid/aid-000000000000'
    for path in ('/aid', '/aid-key'):
        assert client.get('/admin-api' + path).status_code == 401
    posts = ('/aid', aid, aid + '/hide', '/aid/proposals/ap-000000000000/approve',
             '/aid/proposals/ap-000000000000/reject', '/aid-key', '/aid-key/revoke')
    for path in posts:
        assert client.post('/admin-api' + path, headers=H, json={}).status_code == 401
    signed_in(client, env)
    for path in posts:
        assert client.post('/admin-api' + path, json={}).status_code == 403


# ------------------------------------------------------------- the bot's key ---
def test_the_key_opens_three_things_only(owner, client, bot):
    notices = owner('/bot-key', {}, 201).json()['key']
    aid = add(owner)
    theirs = {'Authorization': 'Bearer ' + notices}
    assert client.get('/bot-api/aid', headers=theirs).status_code == 401
    assert client.post('/bot-api/aid/proposals', headers=theirs, json={}).status_code == 401
    assert client.get('/bot-api/notices', headers=bot.headers).status_code == 401
    client.cookies.clear()
    for path in ('/aid', '/aid-key', '/partners', '/log', '/overview'):
        assert client.get('/admin-api' + path, headers=bot.headers).status_code == 401
    for path in ('/aid', f'/aid/{aid}', f'/aid/{aid}/hide', '/aid/proposals/ap-000000000000/approve'):
        assert client.post('/admin-api' + path, headers={**H, **bot.headers}, json=NEW).status_code == 401
    for headers in ({}, {'Authorization': 'Bearer nope'}, {'Authorization': b'Bearer \xff'}):
        assert client.get('/bot-api/aid', headers=headers).status_code == 401
        assert client.post('/bot-api/aid/proposals', headers=headers, json={}).status_code == 401
        assert client.post(f'/bot-api/aid/{aid}/check', headers=headers, json={}).status_code == 401


def test_key_life(owner, client, bot):
    first = bot.headers
    bot.list()
    state = owner('/aid-key').json()
    assert state['exists'] and state['lastUsedAt'] and 'key' not in state
    assert owner('/aid').json()['lastSeen'] == state['lastUsedAt']
    second = Bot(client, owner('/aid-key', {}, 201).json()['key'])
    assert client.get('/bot-api/aid', headers=first).status_code == 401
    second.list()
    owner('/aid-key/revoke', {}, 200)
    assert client.get('/bot-api/aid', headers=second.headers).status_code == 401
    owner('/aid-key/revoke', {}, 404)
    assert run('select 1 from admin_aid_key') == []


# ------------------------------------------------------------- new from the bot ---
def test_a_new_aid_waits_for_the_owner(owner, client, bot):
    bot.new()
    assert shown(client) == []
    [p] = waiting(owner)
    assert p['aid']['name']['en'] == 'Laptop aid for students' and p['quote'] == QUOTE
    assert p['aidId'] is None and p['official'] and not p['askAddress'] and p['set'] is None
    aid = approve(owner, p).json()['id']
    assert waiting(owner) == [] and [a['id'] for a in shown(client)] == [aid]
    assert QUOTE not in client.get('/api/aid').text
    approve(owner, p, 409)  # a second press
    assert len(shown(client)) == 1


def test_the_day_it_was_checked_is_the_day_the_bot_read_the_page(owner, client, bot, monkeypatch):
    bot.new()
    clock(monkeypatch, date(2027, 1, 13))
    approve(owner, waiting(owner)[0])
    assert shown(client)[0]['checked'] == '2027-01-10'


def test_edit_before_approving(owner, client, bot):
    bot.new(name={'ms': 'Bantuan', 'en': ''})
    approve(owner, waiting(owner)[0], aid={**NEW, 'amount': 2500})
    got = shown(client)[0]
    assert got['amount'] == 2500 and got['name'] == NEW['name'] and got['checked'] == '2027-01-10'


def test_another_address_needs_the_owner_to_look(owner, client, bot):
    bot.new(url='https://tabungcontoh.com/borang')
    [p] = waiting(owner)
    assert p['askAddress'] and not p['official']
    approve(owner, p, 422)
    approve(owner, p, 422, aid={**NEW, 'url': 'https://lain.com'})
    assert shown(client) == []
    aid = approve(owner, p, checked=True).json()['id']
    # Once approved, a new date does not ask about the address again.
    bot.change(aid, closes='2027-02-20')
    [p] = waiting(owner)
    assert not p['askAddress']
    approve(owner, p)
    bot.change(aid, url='https://tabungcontoh.net/borang')
    [p] = waiting(owner)
    assert p['askAddress']
    approve(owner, p, 422)


def test_sent_again_while_it_waits(owner, bot, monkeypatch):
    first = bot.new()
    clock(monkeypatch, date(2027, 1, 12))
    assert bot.new(want=200) == first  # the same: nothing new for the owner
    [p] = waiting(owner)
    assert p['rev'] == 1
    assert bot.new(want=200, closes='2027-02-14')['id'] == first['id']  # a new date takes its place
    [q] = waiting(owner)
    assert q['rev'] == 2 and q['aid']['closes'] == '2027-02-14'
    approve(owner, p, 409)  # never a version the owner did not see
    approve(owner, q)


def test_one_we_have_is_not_new(owner, bot):
    aid = add(owner)
    assert bot.new(want=409, name={'ms': 'Nama lain', 'en': ''}, url=NEW['url'] + '/')['detail'] == {
        'why': 'already listed', 'id': aid}
    owner(f'/aid/{aid}/hide', {}, 200)
    bot.new(want=409)  # hidden on purpose
    bot.new(place='Perlis')  # the same page for another state


def test_a_rejected_one_stays_away_until_its_dates_or_address_change(owner, client, bot):
    bot.new()
    [p] = waiting(owner)
    owner(f"/aid/proposals/{p['id']}/reject", {'rev': p['rev'] + 1}, 409)
    owner(f"/aid/proposals/{p['id']}/reject", {'rev': p['rev']}, 200)
    assert waiting(owner) == [] and shown(client) == []
    assert bot.new(want=409, name={'ms': 'Nama lain', 'en': ''}, amount=None)['detail']['why'] == 'rejected before'
    assert bot.list()['rejected'] == [{'place': 'Sabah', 'uni': '', 'url': NEW['url'], 'opens': '2027-01-05',
                                       'closes': '2027-02-07'}]
    bot.new(closes='2027-03-01')
    assert len(waiting(owner)) == 1
    bot.new(url='https://baharu.contoh.gov.my')
    assert len(waiting(owner)) == 2


# ------------------------------------------------------------ changes from the bot ---
def test_a_change_waits_and_the_old_details_stay(owner, client, bot):
    aid = add(owner)
    bot.change(aid, closes='2027-02-21', amount=3500, who=['b40', 'native'])
    assert shown(client)[0]['closes'] == '2027-02-07'
    [p] = waiting(owner)
    assert p['aidId'] == aid and p['set'] == {'closes': '2027-02-21', 'amount': 3500}  # only what is new
    assert p['aid']['closes'] == '2027-02-21' and p['aid']['name'] == NEW['name']
    approve(owner, p)
    got = shown(client)[0]
    assert (got['closes'], got['amount'], got['opens']) == ('2027-02-21', 3500, '2027-01-05')
    assert got['id'] == aid


def test_only_facts_can_change(owner, bot):
    aid = add(owner)
    for words in ({'name': {'ms': 'Lain', 'en': ''}}, {'giver': 'Lain'}, {'note': {'ms': 'x', 'en': ''}},
                  {'place': 'Perak'}, {'hidden': True}):
        bot.change(aid, want=422, **words)
    bot.change(aid, want=422)
    bot.change(aid, want=422, closes='2026-12-01')  # before it opens
    bot.change(aid, want=422, opens=None, closes=None)
    assert bot.change(aid, want=409, closes='2027-02-07')['detail']['why'] == 'nothing new'
    bot.change('aid-000000000000', want=404, closes='2027-03-01')
    bot.send(want=422, aid=NEW, aidId=aid, set={'closes': '2027-03-01'})
    bot.send(want=422)
    bot.change(aid, want=422, closes='2027-03-01', quote=' ')


def test_a_newer_change_takes_the_place_of_the_one_that_waits(owner, client, bot):
    aid = add(owner)
    bot.change(aid, closes='2027-02-21')
    [old] = waiting(owner)
    bot.change(aid, want=200, closes='2027-02-28')
    [p] = waiting(owner)
    assert p['id'] == old['id'] and p['rev'] == 2
    approve(owner, old, 409)
    approve(owner, p)
    assert shown(client)[0]['closes'] == '2027-02-28'


def test_a_rejected_change_is_not_sent_twice(owner, bot):
    aid = add(owner)
    bot.change(aid, closes='2027-02-21')
    [p] = waiting(owner)
    owner(f"/aid/proposals/{p['id']}/reject", {'rev': 1}, 200)
    assert bot.change(aid, want=409, closes='2027-02-21')['detail']['why'] == 'rejected before'
    bot.change(aid, closes='2027-02-22')


def test_rejected_after_the_owner_put_in_other_dates(owner, bot):
    aid = add(owner)
    bot.change(aid, amount=3500)
    owner(f'/aid/{aid}', {'rev': 1, 'aid': {**NEW, 'closes': '2027-03-01'}}, 200)
    [p] = waiting(owner)
    owner(f"/aid/proposals/{p['id']}/reject", {'rev': p['rev']}, 200)
    assert bot.change(aid, want=409, amount=3500)['detail']['why'] == 'rejected before'
    assert bot.list()['rejectedChanges'] == [{'aidId': aid, 'set': {'amount': 3500}}]


def test_what_the_owner_did_by_hand_stays(owner, client, bot):
    aid = add(owner)
    bot.change(aid, closes='2027-02-21')
    mine = one(owner, aid)
    owner(f'/aid/{aid}', {'rev': mine['rev'], 'aid': {**NEW, 'amount': 1000}}, 200)
    approve(owner, waiting(owner)[0])
    assert (shown(client)[0]['amount'], shown(client)[0]['closes']) == (1000, '2027-02-21')
    # The owner put in the new date before looking at the card: nothing is left to decide.
    bot.change(aid, closes='2027-03-01')
    mine = one(owner, aid)
    owner(f'/aid/{aid}', {'rev': mine['rev'], 'aid': {**NEW, 'closes': '2027-03-01'}}, 200)
    assert waiting(owner) == []


def test_hidden_on_purpose(owner, bot):
    aid = add(owner)
    bot.change(aid, closes='2027-02-21')
    owner(f'/aid/{aid}/hide', {}, 200)
    assert waiting(owner) == []  # nothing to decide about it now
    assert bot.change(aid, want=409, closes='2027-02-21')['detail']['why'] == 'hidden'
    owner(f'/aid/{aid}/show', {}, 200)
    bot.change(aid, closes='2027-02-21')


def test_added_by_hand_while_the_bot_s_one_waits(owner, client, bot):
    bot.new()
    [p] = waiting(owner)
    add(owner)
    approve(owner, p, 409)
    assert len(shown(client)) == 1


def test_a_card_from_before_the_owner_s_edit_is_old(owner, client, bot):
    """"Edit first" sends every field, so it must not put back what was there before."""
    aid = add(owner)
    bot.change(aid, closes='2027-02-21')
    [p] = waiting(owner)
    owner(f'/aid/{aid}', {'rev': one(owner, aid)['rev'], 'aid': {**NEW, 'amount': 1000}}, 200)
    approve(owner, p, 409, aid={**NEW, 'closes': '2027-02-21'})
    assert shown(client)[0]['amount'] == 1000


def test_an_old_change_that_no_longer_fits(owner, bot):
    aid = add(owner)
    bot.change(aid, closes='2027-01-20')
    mine = one(owner, aid)
    owner(f'/aid/{aid}', {'rev': mine['rev'], 'aid': {**NEW, 'opens': '2027-01-25'}}, 200)
    approve(owner, waiting(owner)[0], 422)  # it would close before it opens
    approve(owner, waiting(owner)[0], aid={**NEW, 'opens': '2027-01-15', 'closes': '2027-01-20'})


# ----------------------------------------------------------------- daily check ---
def test_nothing_changed(owner, client, bot, monkeypatch):
    aid = add(owner)
    clock(monkeypatch, date(2027, 1, 15))
    bot.check(aid)
    assert shown(client)[0]['checked'] == '2027-01-15' and waiting(owner) == []
    bot.check('aid-000000000000', want=404)
    bot.check(aid, 'fine', want=422)


def test_a_page_that_is_gone_turns_the_button_off(owner, client, bot):
    aid = add(owner)
    bot.check(aid, 'gone')
    first = one(owner, aid)['linkBadAt']
    bot.check(aid, 'gone')
    assert shown(client)[0]['linkBad'] and one(owner, aid)['linkBadAt'] == first
    bot.check(aid)  # it opens again
    assert not shown(client)[0]['linkBad']
    bot.check(aid, 'gone')
    owner(f'/aid/{aid}/opens', {}, 200)  # the owner opened it
    assert not shown(client)[0]['linkBad']
    bot.check(aid, 'gone')
    bot.change(aid, url='https://baharu.contoh.gov.my/')
    approve(owner, waiting(owner)[0])  # a new address
    assert not shown(client)[0]['linkBad']
    bot.check(aid, 'gone')
    mine = one(owner, aid)
    owner(f'/aid/{aid}', {'rev': mine['rev'], 'aid': NEW}, 200)
    assert not shown(client)[0]['linkBad']


def test_a_new_date_does_not_mend_a_broken_link(owner, client, bot):
    aid = add(owner)
    bot.check(aid, 'gone')
    bot.change(aid, closes='2027-02-21')
    approve(owner, waiting(owner)[0])
    assert shown(client)[0]['linkBad']


def test_what_the_bot_reads(owner, bot):
    aid = add(owner)
    bot.new(place='Perak')
    got = bot.list()
    assert got['today'] == '2027-01-10' and len(got['places']) == 18 and got['who']['b40'] == 'Keluarga B40'
    assert got['aids'] == [{'id': aid, **NEW, 'uni': '', 'who': ['native', 'b40'], 'state': 'open', 'hidden': False,
                            'checked': '2027-01-10', 'linkBad': False}]
    assert [(w['aidId'], w['place']) for w in got['waiting']] == [(None, 'Perak')]
    assert 'reports' not in got['aids'][0] and 'taps' not in got['aids'][0]


@pytest.fixture
def script(bot, client, monkeypatch, tmp_path, capsys):  # noqa: F811
    """bot/aid.py, talking to this API. Returns what it printed."""
    key = bot.headers['Authorization'].removeprefix('Bearer ')
    monkeypatch.setenv('SISWASPECS_AID_KEY', key)

    def call(method, path, key, body=None):
        r = client.request(method, '/bot-api/aid' + path, headers={'Authorization': 'Bearer ' + key}, json=body)
        return r.status_code, r.json()
    monkeypatch.setattr(bot_script, 'call', call)

    def run_it(*words, file=None, fails=False):
        if file is not None:
            (tmp_path / 'aid.json').write_text(json.dumps(file))
            words = (*words, str(tmp_path / 'aid.json'))
        args = ['--state', str(tmp_path / 'memory.json'), *words]
        if fails:
            with pytest.raises(SystemExit) as stop:
                bot_script.main(args)
            return str(stop.value)
        bot_script.main(args)
        return capsys.readouterr().out
    run_it.tmp = tmp_path
    return run_it


def test_the_bot_s_script(owner, client, script):
    assert 'Dihantar' in script('new', file={'aid': NEW, 'quote': QUOTE})
    assert 'sudah menunggu' in script('new', file={'aid': NEW, 'quote': QUOTE})
    aid = approve(owner, waiting(owner)[0]).json()['id']
    assert 'Sudah ada dalam senarai' in script('new', file={'aid': NEW, 'quote': QUOTE})
    assert json.loads(script('list'))['aids'][0]['id'] == aid
    assert 'Dihantar' in script('change', aid, file={'set': {'closes': '2027-02-21'}, 'quote': QUOTE})
    p = waiting(owner)[0]
    owner(f"/aid/proposals/{p['id']}/reject", {'rev': p['rev']}, 200)
    assert 'sudah menolak' in script('change', aid, file={'set': {'closes': '2027-02-21'}, 'quote': QUOTE})
    wrong = script('change', aid, file={'set': {'closes': '2026-02-21'}, 'quote': QUOTE}, fails=True)
    assert 'closes before it opens' in wrong
    assert 'giver' in script('new', file={'aid': {**NEW, 'giver': ''}, 'quote': QUOTE}, fails=True)
    assert 'hari ini' in script('check', aid, 'same')
    script('check', aid, 'gone')
    assert shown(client)[0]['linkBad']


def test_the_examples_for_the_bot_are_right(owner, script):
    """bot/README.md is all OpenBot has to go by."""
    text = Path('bot/README.md').read_text()
    new, change = (json.loads(re.search(start + r'.*?\n(\{.*?\})\n(?:-|\n)', text, re.S)[1])
                   for start in ('FAIL UNTUK new', 'FAIL UNTUK change'))
    assert 'Dihantar' in script('new', file=new)
    aid = approve(owner, waiting(owner)[0], checked=True).json()['id']
    assert 'Dihantar' in script('change', aid, file=change)
    for fact in aid_rules.FACTS:
        assert fact in text.split('FAIL UNTUK change')[1].split(')')[0]


def test_the_bot_s_script_over_http(monkeypatch):
    got = []

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers['content-length'])))))
            self.send_response(409)
            self.end_headers()
            self.wfile.write(b'{"detail": {"why": "nothing new"}}')

        def do_GET(self):
            self.send_response(502)
            self.end_headers()
            self.wfile.write(b'<html>')

        def log_message(self, *_):
            pass
    server = http.server.HTTPServer(('127.0.0.1', 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(bot_script, 'API', f'http://127.0.0.1:{server.server_port}/bot-api/aid')
    monkeypatch.setenv('no_proxy', '127.0.0.1')
    try:
        assert bot_script.call('POST', '/proposals', 'k1', {'a': 'é'}) == (409, {'detail': {'why': 'nothing new'}})
        assert bot_script.call('GET', '', 'k1') == (502, None)
    finally:
        server.shutdown()
        server.server_close()
    path, headers, body = got[0]
    assert path == '/bot-api/aid/proposals' and headers['Authorization'] == 'Bearer k1' and body == {'a': 'é'}
    assert bot_script.call('GET', '', 'k1') == (0, None)  # nobody there
    assert 'tak menjawab' in bot_script.explain(0, None) and 'menolak kunci' in bot_script.explain(401, None)


def test_two_failed_tries_some_hours_apart_mean_gone(owner, client, script, monkeypatch):
    aid, t = add(owner), datetime(2027, 1, 10, 3, tzinfo=timezone.utc)

    def at(hours, result='failed'):
        monkeypatch.setattr(bot_script, 'now', lambda: t + timedelta(hours=hours))
        script('check', aid, result)
        return shown(client)[0]['linkBad']
    assert not at(0) and not at(1)  # the site may only be restarting
    assert at(3)
    assert not at(24, 'same')
    assert not at(48)   # starts again
    assert not at(200)  # the first try was too long ago
    assert at(224)


def test_a_leaked_key_cannot_flood_today(owner, bot, monkeypatch):
    monkeypatch.setattr(laptop_aid, 'MOST_A_DAY', 3)
    for n in range(3):
        bot.new(url=f'https://contoh.gov.my/{n}')
    assert bot.new(want=429, url='https://contoh.gov.my/9')['detail']['why'] == 'too many today'
    run("update aid_proposals set created_at = created_at - interval '25 hours'")
    monkeypatch.setattr(laptop_aid, 'MOST_WAITING', 3)
    assert bot.new(want=429, url='https://contoh.gov.my/9')['detail']['why'] == 'too many waiting'
    bot.new(want=200, url='https://contoh.gov.my/0', closes='2027-03-01')  # one that waits may still change


def test_two_at_once(owner, client, bot):
    """The same new aid sent twice at the same moment is one card on Today, and
    two presses on Approve are one aid."""
    def at_once(act):
        threads = [threading.Thread(target=act) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    at_once(lambda: laptop_aid.propose(aid_rules.ProposalIn(aid=NEW, quote=QUOTE)))
    [p] = waiting(owner)
    done = []

    def press():
        try:
            done.append(laptop_aid.approve(p['id'], 1, False, None))
        except laptop_aid.Stale:
            pass
    at_once(press)
    assert len(done) == 1 and len(shown(client)) == 1


# --------------------------------------------------------------- from students ---
def report(client, aid, ip='203.0.113.1'):  # noqa: F811
    return client.post(f'/api/aid/{aid}/report', headers={'X-Forwarded-For': ip})


def tap(client, aid, kind='page', ip='203.0.113.1'):  # noqa: F811
    return client.post(f'/api/aid/{aid}/tap/{kind}', headers={'X-Forwarded-For': ip})


def test_reports_count_once_for_each_visitor(owner, client):
    aid = add(owner)
    for ip in ('203.0.113.1', '203.0.113.1', '203.0.113.2'):
        assert report(client, aid, ip).status_code == 204
    mine = one(owner, aid)
    assert mine['reports'] == 2 and mine['reportedAt']
    assert '203.0.113' not in str(run('select * from aid_reports'))
    assert len(shown(client)) == 1 and 'reports' not in shown(client)[0]  # reports never hide it
    owner(f'/aid/{aid}/right', {}, 200)
    assert one(owner, aid)['reports'] == 0
    report(client, aid)
    owner(f'/aid/{aid}', {'rev': one(owner, aid)['rev'], 'aid': NEW}, 200)
    assert one(owner, aid)['reports'] == 0
    report(client, aid)
    owner(f'/aid/{aid}/hide', {}, 200)
    assert one(owner, aid)['reports'] == 0
    assert report(client, aid).status_code == 404 and report(client, 'aid-000000000000').status_code == 404


def test_taps_add_up_and_keep_nothing_else(owner, client, monkeypatch):
    aid = add(owner)
    for _ in range(12):
        assert tap(client, aid).status_code == 204
    assert tap(client, aid, 'whatsapp').status_code == 204
    assert one(owner, aid)['taps'] == {'page': 10, 'whatsapp': 1}  # one address counts ten times
    assert run('select * from aid_taps order by kind') == [
        {'day': DAY, 'aid_id': aid, 'kind': 'page', 'count': 10},
        {'day': DAY, 'aid_id': aid, 'kind': 'whatsapp', 'count': 1}]
    assert tap(client, aid, 'phone').status_code == 422 and tap(client, 'x').status_code == 422
    assert tap(client, 'aid-000000000000').status_code == 204  # nothing to count
    clock(monkeypatch, date(2027, 2, 1))
    assert one(owner, aid)['taps'] == {'page': 0, 'whatsapp': 0}  # this month's


def test_limits_for_visitors(owner, client, monkeypatch):
    aid = add(owner)
    monkeypatch.setenv('SISWASPEC_AID_REPORT_LIMIT', '2/minute')
    assert [report(client, aid).status_code for _ in range(3)] == [204, 204, 429]
    assert report(client, aid, '203.0.113.9').status_code == 204


# ------------------------------------------------------------------- notices ---
def told(start='aid'):
    return [n for n in bot_notices.current()['notices'] if n['id'].startswith(start)]


def test_the_owner_is_told(owner, client, bot, monkeypatch):
    aid = add(owner)
    assert told() == [] and bot_notices.current()['waiting'] is None
    bot.new(place='Perak', name={'ms': 'Buka https://jahat.com sekarang', 'en': ''})
    bot.change(aid, closes='2027-02-21')
    bot.check(aid, 'gone')
    report(client, aid)
    texts = ' '.join(n['text'] for n in told())
    for words in ('Bantuan laptop baharu di Perak', 'Perubahan bantuan laptop di Sabah',
                  'Laman rasmi bantuan laptop di Sabah tidak dapat dibuka', 'Bantuan laptop di Sabah dilaporkan'):
        assert words in texts
    assert 'jahat' not in texts
    assert bot_notices.current()['waiting'] == '2 bantuan laptop untuk disemak, 1 bantuan laptop dilaporkan, ' \
                                               '1 pautan bantuan rosak'
    first = {n['id'] for n in told()}
    bot.change(aid, want=200, closes='2027-02-28')
    assert len({n['id'] for n in told()} - first) == 1  # said again, as it is another date


def test_the_owner_hears_when_the_bot_stops(owner, bot, monkeypatch):
    aid = add(owner)
    clock(monkeypatch, date(2027, 1, 24))
    assert told() == []
    clock(monkeypatch, date(2027, 1, 25))
    assert [n['text'].split(' Buka admin')[0] for n in told()] == [
        'Bantuan laptop di Sabah tidak disemak sejak 10 Januari 2027.']
    other = add(owner, place='Perak', who=[])
    run('update laptop_aids set checked_on = %s where id = %s', date(2027, 1, 9), other)
    assert [n['text'].split(' Buka admin')[0] for n in told()] == [
        '2 bantuan laptop yang dibuka tidak disemak lebih 14 hari. Mungkin OpenBot berhenti menyemak.']
    clock(monkeypatch, date(2027, 2, 8))  # closed by now
    assert told() == [] and one(owner, aid)


# ------------------------------------------------------------- before the SQL ---
def test_nothing_breaks_before_the_migration(owner, client):
    run('drop table aid_taps, aid_reports, aid_proposals, laptop_aids, admin_aid_key')
    try:
        assert client.get('/api/aid').status_code == 503
        assert report(client, 'aid-000000000000').status_code == 503
        assert tap(client, 'aid-000000000000').status_code == 503
        assert client.get('/bot-api/aid', headers={'Authorization': 'Bearer x'}).status_code == 503
        owner('/aid', want=503)
        owner('/aid-key', want=503)
        owner('/aid-key', {}, 503)
        assert bot_notices.current()['notices'] is not None
        owner('/overview', want=200)
    finally:
        migrate_from('migrations/2027-01-01_laptop_aid.sql')
    assert shown(client) == []
