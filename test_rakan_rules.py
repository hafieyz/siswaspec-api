"""Rakan rules that need no database."""
import json
from datetime import date

import pytest
from pydantic import ValidationError

import rakan_rules as rules
from rakan_rules import ApplicationIn, Content

FORM = {'shopName': 'Kedai Komputer Contoh', 'address': '12, Jalan Contoh', 'area': 'Cheras',
        'contactName': 'Contoh', 'whatsapp': '012-345 6789', 'ssm': '202601012345 (1234567-A)',
        'services': ['windows', 'ssd'], 'agreeRules': True, 'agreeStore': True}
CARD = {'name': 'Kedai Komputer Contoh', 'place': 'Cheras, Kuala Lumpur',
        'hours': 'Mo-Sa 10:00-19:00; Su off', 'phone': '03-9100 0000', 'whatsapp': '012-345 6789',
        'services': [{'key': 'windows', 'priceRm': 50}, {'key': 'screen', 'priceRm': None}],
        'pricesOn': '2026-12-24',
        'offer': {'ms': '10% diskaun upah servis', 'en': '10% off labour', 'code': 'UPTM10'},
        'photos': [{'id': 'a' * 32, 'label': 'front'}]}


@pytest.mark.parametrize('typed', ['012-345 6789', '+60 12 345 6789', '60123456789', '(012) 3456789'])
def test_one_number_however_typed(typed):
    assert rules.mobile(typed) == '60123456789'


def test_eleven_digit_and_office_numbers():
    assert rules.mobile('011-2345 6789') == '601123456789'
    assert rules.mobile('03-9100 0000') == '60391000000'


@pytest.mark.parametrize('typed', ['', '12345', '012-345 67', '+65 8123 4567', '0123456789012', 'abc'])
def test_not_a_number(typed):
    with pytest.raises(ValueError):
        rules.mobile(typed)


def test_ssm_compared_without_marks():
    assert rules.ssm_key('jm 0123456-a') == rules.ssm_key('JM0123456-A') == 'JM0123456A'


def form(**kw):
    return ApplicationIn(**{**FORM, **kw})


def test_form_is_tidied():
    a = form(shopName='  Kedai\n\u202eKomputer\x00 ')
    assert a.shopName == 'Kedai Komputer' and a.whatsapp == '60123456789'


@pytest.mark.parametrize('bad', [
    {'shopName': ' \u200b '}, {'shopName': 'x' * 81}, {'address': 'x' * 301}, {'ssm': 'tiada'},
    {'services': []}, {'services': ['windows', 'windows']}, {'services': ['jual rumah']},
    {'agreeRules': False}, {'agreeStore': False}, {'whatsapp': '12'}])
def test_form_refuses(bad):
    with pytest.raises(ValidationError):
        form(**bad)


def card(**kw):
    return Content(**{**CARD, **kw})


def test_card_accepted_and_empty_draft_allowed():
    c = card()
    assert (c.phone, c.whatsapp) == ('60391000000', '60123456789')
    assert rules.missing(c) == []
    assert rules.missing(Content()) == ['name', 'place', 'hours', 'whatsapp', 'services']
    # A price needs the date it was confirmed; "by quote" alone does not.
    assert rules.missing(card(pricesOn=None)) == ['pricesOn']
    assert rules.missing(card(pricesOn=None, services=[{'key': 'ssd'}])) == []
    # A shop may offer every service on the list.
    assert len(card(services=[{'key': k} for k in rules.SERVICES]).services) == 10


@pytest.mark.parametrize('hours', ['10am', 'Mo-Sa 19:00-10:00', 'Mo 25:00-26:00', 'Su off',
                                   'Mo-Sa 10:00-19:00; esok'])
def test_hours_the_site_cannot_read_are_refused(hours):
    with pytest.raises(ValidationError):
        card(hours=hours)


@pytest.mark.parametrize('bad', [
    {'services': [{'key': 'ssd'}, {'key': 'ssd'}]},
    {'services': [{'key': 'ssd', 'priceRm': 0}]},
    {'offer': {'ms': 'x', 'code': 'uptm10'}},
    {'offer': {'ms': '', 'code': 'UPTM10'}},
    {'photos': [{'id': 'a' * 32, 'label': 'front'}] * 2},
    {'photos': [{'id': f'{n:032x}', 'label': 'front'} for n in range(6)]},
    {'photos': [{'id': '../x', 'label': 'front'}]},
    {'pricesOn': '2999-01-01'}, {'notes': 'rahsia'}])
def test_card_refuses(bad):
    with pytest.raises(ValidationError):
        card(**bad)


@pytest.mark.parametrize('kind,kept', [
    ('website', 'https://kedaicontoh.com.my'), ('website', 'https://www.kedaicontoh.my/servis/laptop-1'),
    ('website', 'https://kedai.contoh.site/%E5%BA%97'), ('website', 'https://facebook.com.my'),
    ('facebook', 'kedaicontoh'),
    ('facebook', 'Kedai-Contoh-100123'), ('facebook', 'profile.php?id=100123'),
    ('facebook', 'share/1AbCdEf'), ('facebook', 'p/Kedai-Contoh-100123'),
    ('facebook', 'people/Kedai-Contoh/100123'), ('instagram', 'kedai.contoh_1'),
    ('threads', 'kedai.my'), ('tiktok', 'kedaicontoh')])
def test_links_in_the_form_the_site_keeps(kind, kept):
    assert card(links={kind: kept}).model_dump(mode='json')['links'] == {kind: kept}


@pytest.mark.parametrize('kind,bad', [
    ('website', 'http://kedaicontoh.com.my'), ('website', 'javascript:alert(1)'), ('website', 'kedaicontoh.com.my'),
    ('website', 'https://kedaicontoh.com.my/'), ('website', 'https://kedaicontoh.com.my/?ref=1'),
    ('website', 'https://kedaicontoh.com.my/#a'), ('website', 'https://a@kedaicontoh.com.my'),
    ('website', 'https://kedaicontoh.com.my:8080'), ('website', 'https://10.20.30.40'),
    ('website', 'https://localhost'), ('website', 'https://Kedai.com'), ('website', 'https://kedai.com/a b'),
    ('website', 'https://kedai.com/"onclick'), ('website', 'https://kedai.com\n'),
    ('website', 'https://kedai.com/' + 'x' * 200),
    ('website', 'https://www.instagram.com/kedaicontoh'), ('website', 'https://m.facebook.com/kedaicontoh'),
    ('website', 'https://www.threads.net/@kedaicontoh'), ('website', 'https://vt.tiktok.com/abc'),
    ('website', 'https://shopee.com.my/kedaicontoh'), ('website', 'https://www.lazada.com.my/shop/x'),
    ('facebook', 'https://facebook.com/kedaicontoh'), ('facebook', '../login'), ('facebook', '..'), ('facebook', 'share/p/1AbCdEf'),
    ('facebook', 'kedai?x=1'), ('instagram', '@kedaicontoh'), ('instagram', 'kedai/contoh'),
    ('threads', 'kedai contoh'), ('tiktok', 'kedai\n'), ('tiktok', ''), ('shopee', 'kedaicontoh')])
def test_links_refused(kind, bad):
    with pytest.raises(ValidationError):
        card(links={kind: bad})


def test_no_links_are_not_kept():
    assert card(links={'website': None, 'tiktok': 'kedaicontoh'}).model_dump()['links'] == {'tiktok': 'kedaicontoh'}
    # Cards from before have no links at all; one without any looks the same.
    assert rules.stored({'name': 'Kedai', 'links': {}}) == {'name': 'Kedai'}


def test_months():
    assert rules.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert rules.add_months(date(2026, 12, 24), 3) == date(2027, 3, 24)


def test_campuses_near():
    assert len(rules.CAMPUSES) == 21
    near = [c['id'] for c in rules.campuses_near(3.1276, 101.7374)]
    assert 'uptm' in near and 'usm' not in near


def row(**kw):
    return {'id': 'rk-1', 'shop_id': 'o-n1', 'lat': 3.12, 'lon': 101.73, 'status': 'published',
            'ends_on': date(2027, 3, 24), 'live': json.loads(card().model_dump_json()),
            'contact_name': 'RAHSIA', 'contact_phone': '60199999999', 'ssm': 'RAHSIA', **kw}


def test_live_until_seven_days_after_the_end():
    assert rules.is_live(row(), date(2027, 3, 31))
    assert not rules.is_live(row(), date(2027, 4, 1))
    assert not rules.is_live(row(status='ended'), date(2027, 1, 1))
    assert not rules.is_live(row(live=None), date(2027, 1, 1))


def test_public_card_has_only_these_keys():
    out = rules.public_card(row(), date(2026, 12, 30))
    assert set(out) == {'id', 'shopId', 'lat', 'lon', 'name', 'place', 'hours', 'phone', 'whatsapp',
                        'services', 'pricesOn', 'askPrice', 'closedUntil', 'offer', 'photos', 'reach', 'links'}
    assert out['id'] == 'rk-1' and out['askPrice'] is False
    assert out['services'][0] == {'key': 'windows', 'priceRm': 50}
    before = row()
    del before['live']['links']  # a card from before links
    assert not rules.public_card(before, date(2026, 12, 30))['links']
    assert 'RAHSIA' not in str(out) and '60199999999' not in str(out)


def test_old_prices_are_not_sent():
    assert rules.public_card(row(), date(2027, 4, 24))['askPrice'] is False
    out = rules.public_card(row(), date(2027, 4, 25))
    assert out['askPrice'] is True and out['pricesOn'] is None
    assert [s['priceRm'] for s in out['services']] == [None, None]
