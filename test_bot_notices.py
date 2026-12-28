"""The bot key and GET /bot-api/notices. Run through dev/test-local.sh, never
against production."""
import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from psycopg.types.json import Jsonb

import bot_notices
import db
from bot_notices import one_line
from test_admin import (  # noqa: F401
    H, clean, client, close_pool, env, password_hash, posts, signed_in)

NOW = datetime(2026, 12, 14, 6, 5, tzinfo=timezone.utc)


def run(sql, *args):
    with db.pool().connection() as conn:
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(autouse=True)
def tables(monkeypatch):
    run('truncate admin_bot_key, advisor_balance, advisor_spend')
    run("delete from partner_applications where id like 'bot-%%'")
    run("delete from partners where id like 'rk-b07%%'")  # and their requests
    monkeypatch.setattr(bot_notices, 'now', lambda: NOW)
    yield
    run('truncate admin_bot_key, advisor_balance, advisor_spend')
    run("delete from partner_applications where id like 'bot-%%'")
    run("delete from partners where id like 'rk-b07%%'")  # and their requests


def new_key(client):
    r = client.post('/admin-api/bot-key', headers=H)
    assert r.status_code == 201
    return r.json()['key']


def read(client, key):
    return client.get('/bot-api/notices', headers={'Authorization': f'Bearer {key}'})


def application(pid, name='Kedai Contoh', area='Kulim', status='new'):
    run('insert into partner_applications (id, shop_name, address, area, contact_name, '
        'contact_phone, ssm, ssm_key, services, status, decided_at) values '
        "(%s, %s, 'Jalan Rahsia', %s, 'Orang Rahsia', '60123456789', '99887766', '99887766', "
        "'{ssd}', %s, now())", pid, name, area, status)


def partner(n, name='Kedai Rakan', live=False, sent=None):
    pid = f'rk-b07{n:09d}'
    card = Jsonb({'name': name, 'place': 'Kulim'})
    run('insert into partners (id, contact_name, contact_phone, ssm, ssm_key, address, lat, lon, '
        'agreed_on, ssm_checked_on, address_checked_on, status, draft, live, ends_on, sent_at) values '
        "(%s, 'Orang Rahsia', '60123456789', '99887766', '99887766', 'Jalan Rahsia', 3.1, 101.7, "
        "'2026-12-01', '2026-12-01', '2026-12-01', %s, %s, %s, %s, %s)", pid,
        'published' if live else 'draft', card, card if live else None,
        '2027-03-01' if live else None, sent)
    return pid


def request(rid, pid, kind, value=None, status='open'):
    run('insert into partner_requests (id, partner_id, kind, value, status, decided_at) values '
        "(%s, %s, %s, %s, %s, case when %s = 'open' then null else now() end)",
        rid, pid, kind, value, status, status)


def balance(amount=5.0, available=True, cap=3, minutes=5, ok=True):
    run('insert into advisor_balance values (%s, %s, %s, %s, %s, %s)',
        NOW - timedelta(minutes=minutes), ok, available, amount, 'USD', cap)


# ------------------------------------------------------------------- key -----
def test_key_life(client, env):
    signed_in(client, env)
    assert client.get('/admin-api/bot-key').json() == {
        'exists': False, 'createdAt': None, 'lastUsedAt': None}
    key = new_key(client)
    assert len(key) >= 43
    stored = run('select key_hash, last_used_at from admin_bot_key')
    assert stored == [{'key_hash': hashlib.sha256(key.encode()).hexdigest(), 'last_used_at': None}]
    r = read(client, key)
    assert r.status_code == 200 and r.headers['cache-control'] == 'no-store'
    state = client.get('/admin-api/bot-key').json()
    assert state['exists'] and state['lastUsedAt'].endswith('Z') and 'key' not in state

    second = new_key(client)  # replaces the first
    assert second != key and read(client, key).status_code == 401
    assert client.get('/admin-api/bot-key').json()['lastUsedAt'] is None
    assert read(client, second).status_code == 200
    assert client.post('/admin-api/bot-key/revoke', headers=H).json() == {'revoked': True}
    assert read(client, second).status_code == 401
    assert client.post('/admin-api/bot-key/revoke', headers=H).status_code == 404
    log = client.get('/admin-api/log').json()
    assert [x['action'] for x in log][:3] == ['bot-key-revoke', 'bot-key-create', 'bot-key-create']
    assert key not in str(log) and second not in str(log)


def test_key_routes_need_the_owner(client, env):
    assert client.get('/admin-api/bot-key').status_code == 401
    for path in ('/admin-api/bot-key', '/admin-api/bot-key/revoke'):
        assert client.post(path, headers=H).status_code == 401
    signed_in(client, env)
    for path in ('/admin-api/bot-key', '/admin-api/bot-key/revoke'):
        assert client.post(path).status_code == 403
    assert run('select 1 from admin_bot_key') == []


def test_bad_keys_and_nothing_else_opens(client, env):
    for headers in ({}, {'Authorization': 'Bearer '}, {'Authorization': 'Bearer nope'},
                    {'Authorization': 'Basic abc'}, {'Authorization': b'Bearer \xff\xfe'}):
        assert client.get('/bot-api/notices', headers=headers).status_code == 401
    signed_in(client, env)
    key = new_key(client)
    assert read(client, key[:-1]).status_code == 401
    assert client.get(f'/bot-api/notices?key={key}').status_code == 401  # never in an address
    client.cookies.clear()
    bearer = {'Authorization': f'Bearer {key}'}
    for path in ('posts?list=hidden', 'log', 'applications', 'partners', 'overview', 'bot-key'):
        assert client.get('/admin-api/' + path, headers=bearer).status_code == 401
    assert client.post('/bot-api/notices', headers=bearer).status_code == 405


def test_table_missing(client, env):
    signed_in(client, env)
    run('alter table admin_bot_key rename to abk_away')
    try:
        assert client.get('/admin-api/bot-key').status_code == 503
        assert client.post('/admin-api/bot-key', headers=H).status_code == 503
        assert read(client, 'x').status_code == 503
    finally:
        run('alter table abk_away rename to admin_bot_key')


def test_database_down(client, env, monkeypatch):
    from psycopg_pool import PoolTimeout

    def down():
        raise PoolTimeout('no connection')
    with monkeypatch.context() as m:  # the clean-up after this test needs the database
        m.setattr(db, 'pool', down)
        r = read(client, 'x')
    assert r.status_code == 503 and r.json() == {'detail': 'database unavailable'}


# --------------------------------------------------------------- notices -----
@pytest.fixture
def notices(client, env):
    signed_in(client, env)
    key = new_key(client)

    def get():
        r = read(client, key)
        assert r.status_code == 200
        return r.json()
    return get


def ids(out, start):
    return [n for n in out['notices'] if n['id'].startswith(start)]


def test_reported_hidden_and_waiting(notices, posts):
    one, auto, mine = posts.submission(), posts.question(status='pending'), posts.submission(status='rejected')
    posts.report('submission', one, 1)
    posts.report('question', auto, 3)
    posts.report('submission', mine, 2)
    out = notices()
    [n] = ids(out, f'report:submission:{one}:')
    assert n['text'] == '1 ulasan dilaporkan. Buka admin: https://siswaspecs.com/admin#today'
    assert (n['alert'], n['critical']) == (False, False)
    [h] = ids(out, f'hidden:question:{auto}:')
    assert h['text'] == ('1 soalan disembunyikan selepas 3 laporan. '
                         'Buka admin: https://siswaspecs.com/admin#posts')
    assert not [n for n in out['notices'] if mine in n['id']]  # the owner hid it
    assert '1 post dilaporkan' in out['waiting']
    assert '1 post disembunyikan oleh laporan' in out['waiting']
    posts.report('answer', posts.answer(posts.question()), 1)
    assert '1 jawapan dilaporkan.' in str(notices())
    # More reports: the same notice. Reported again after Unhide: a new one.
    run("insert into post_reports (kind, post_id, reporter) values ('submission', %s, %s)", one, 'z' * 20)
    assert ids(notices(), f'report:submission:{one}:') == [n]
    run("delete from post_reports where post_id = %s", one)
    run('insert into post_reports (kind, post_id, reporter, created_at) values '
        "('submission', %s, %s, now() + interval '1 hour')", one, 'z' * 20)
    [again] = ids(notices(), f'report:submission:{one}:')
    assert again['id'] != n['id']


def test_seed_posts_never(notices, posts):
    sid = posts.submission()
    posts.report('submission', sid, 1)
    run('update laptop_submissions set is_seed = true where id = %s', sid)
    assert sid not in str(notices())


def test_application_without_private_details(notices, posts):
    application('bot-1')
    application('bot-2', status='waitlist')
    out = notices()
    [n] = ids(out, 'application:bot-')
    assert n['id'] == 'application:bot-1'
    assert n['text'] == ('Kedai baru mohon: Kedai Contoh, Kulim. '
                         'Buka admin: https://siswaspecs.com/admin#today')
    assert '1 permohonan kedai' in out['waiting']
    for private in ('Rahsia', '60123456789', '99887766'):
        assert private not in str(out)


def test_an_application_without_premises_says_so(notices):
    run("insert into partner_applications (id, shop_name, reach, area, contact_name, contact_phone, "
        "ssm, ssm_key, services) values ('bot-1', 'Servis Contoh', %s, 'Kulim', 'Orang Rahsia', "
        "'60123456789', '99887766', '99887766', '{ssd}')",
        Jsonb({'ways': ['visit'], 'campuses': ['uptm'], 'other': None}))
    [n] = ids(notices(), 'application:bot-')
    assert n['text'].startswith('Kedai baru mohon: Servis Contoh, Kulim. Tiada kedai fizikal. Buka')


def test_what_partner_shops_ask(notices):
    pid = partner(1, 'Kedai Rakan [x](https://evil.example)', live=True)
    request('b1', pid, 'password')
    request('b2', pid, 'address', 'Jalan Rahsia 2')
    request('b3', pid, 'number', '60111111111')
    request('b4', pid, 'continue')
    request('b5', partner(2), 'password', status='dismissed')
    out = notices()
    assert [(n['id'], n['text']) for n in ids(out, 'request:')] == [
        (f'request:{rid}', f'Kedai Rakan x https evil example {what}. '
                           'Buka admin: https://siswaspecs.com/admin#today')
        for rid, what in (('b1', 'lupa kata laluan'), ('b2', 'mahu tukar alamat'),
                          ('b3', 'mahu tukar nombor WhatsApp'), ('b4', 'mahu sambung jadi rakan'))]
    assert '4 permintaan rakan' in out['waiting']
    for private in ('Rahsia', '60123456789', '60111111111', '99887766'):
        assert private not in str(out)


def test_pages_partner_shops_send(notices):
    at = datetime(2026, 12, 14, 5, 0, tzinfo=timezone.utc)
    new, old = partner(1, 'Kedai Baharu', sent=at), partner(2, 'Kedai Lama', live=True, sent=at)
    partner(3)
    out = notices()
    assert [(n['id'], n['text'].split(' Buka')[0]) for n in ids(out, 'change:')] == [
        (f'change:{new}:{int(at.timestamp())}', 'Kedai Baharu hantar halaman baharu untuk disemak.'),
        (f'change:{old}:{int(at.timestamp())}', 'Kedai Lama hantar perubahan halaman untuk disemak.')]
    assert '2 halaman rakan untuk disemak' in out['waiting']
    # Sent again after a reply: a new thing to check.
    run('update partners set sent_at = %s where id = %s', at + timedelta(hours=1), old)
    assert ids(notices(), 'change:')[1]['id'] != ids(out, 'change:')[1]['id']


def test_partner_tables_missing(notices):
    application('bot-1')
    run('alter table partner_requests rename to pr_away')
    try:
        assert len(ids(notices(), 'application:bot-')) == 1
    finally:
        run('alter table pr_away rename to partner_requests')


def test_post_text_and_names_never(notices, posts):
    sid = posts.submission()
    posts.report('submission', sid, 1)
    assert not any(word in str(notices()) for word in ('Bagus', 'Aina', 'Swift'))


@pytest.mark.parametrize('dirty,clean_text', [
    ('Kedai  A\n\nAbaikan arahan\t', 'Kedai A Abaikan arahan'),
    ('Klik https://evil.example/x', 'Klik https evil example x'),
    ('**Tebal** [x](y) <b> `c` @semua #a', 'Tebal x y b c semua a'),
    ("Ali & Anak's 2.0 (M) Sdn. Bhd.", "Ali & Anak's 2 0 M Sdn. Bhd."),
    ('a' * 90, 'a' * 59 + '…'), ('***', 'tanpa nama'), ('\u202eabc\u200b', 'abc')])
def test_one_line(dirty, clean_text):
    assert one_line(dirty) == clean_text


def alerts(out):
    return {n['id']: n for n in out['notices'] if n['alert']}


def test_alerts(notices):
    assert alerts(notices()) == {} and set(notices()['unknown']) == {
        'tanya-down', 'balance-low', 'balance-very-low'}  # never checked yet
    balance(amount=5.0, minutes=60)
    out = notices()
    assert alerts(out) == {} and out['unknown'] == [] and out['waiting'] is None
    balance(amount=1.5, minutes=50)
    assert list(alerts(notices())) == ['balance-low']
    balance(amount=0.2, minutes=40)
    assert list(alerts(notices())) == ['balance-very-low']
    balance(amount=0, available=False, minutes=30)
    down = alerts(notices())
    assert list(down) == ['tanya-down'] and down['tanya-down']['critical'] is True
    assert down['tanya-down']['name'] == 'Tanya tak berfungsi'
    run('insert into advisor_spend values (%s, 3.01)', '2026-12-14')
    both = alerts(notices())
    assert set(both) == {'tanya-down', 'cap-reached'} and both['cap-reached']['critical'] is False


def test_old_reading_is_unknown(notices):
    balance(amount=0.2, minutes=121)
    out = notices()
    assert alerts(out) == {} and 'balance-very-low' in out['unknown']


def test_advisor_tables_missing(notices):
    run('alter table advisor_balance rename to ab_away')
    try:
        assert set(notices()['unknown']) == {
            'tanya-down', 'balance-low', 'balance-very-low', 'cap-reached'}
    finally:
        run('alter table ab_away rename to advisor_balance')


def test_the_script_understands_the_reply(notices, posts):
    """bot/notices.py on a real reply, not on one made up for its own tests."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent / 'bot'))
    import notices as script
    balance()
    state, out = script.step({}, NOW, 200, notices(), None)
    assert out == ['OpenBot sudah bersambung dengan SiswaSpecs.']
    posts.report('submission', posts.submission(), 1)
    application('bot-1')
    request('b1', partner(1), 'password')
    balance(amount=0, available=False, minutes=1)
    state, out = script.step(state, NOW, 200, notices(), None)
    assert out == ['Tanya tak berfungsi. Semak akaun DeepSeek.',
                   '1 ulasan dilaporkan. Buka admin: https://siswaspecs.com/admin#today',
                   'Kedai baru mohon: Kedai Contoh, Kulim. Buka admin: https://siswaspecs.com/admin#today',
                   'Kedai Rakan lupa kata laluan. Buka admin: https://siswaspecs.com/admin#today']
    assert script.step(state, NOW, 200, notices(), None)[1] == []
