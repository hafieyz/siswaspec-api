"""bot/notices.py: what is said, when, and how often. No network, no database."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / 'bot'))
import notices as script  # noqa: E402
from notices import MYT, late_prices  # noqa: E402

GOOD = object()


def note(id_, text=None, **kw):
    return {'id': id_, 'alert': False, 'critical': False, 'text': text or f'text {id_}', **kw}


def alert(id_, name, critical=False):
    return note(id_, f'{name}. Semak.', alert=True, name=name, critical=critical)


DOWN = alert('tanya-down', 'Tanya tak berfungsi', critical=True)
LOW, VERY = alert('balance-low', 'Baki rendah'), alert('balance-very-low', 'Baki hampir habis')


class Bot:
    """Runs the script at a Malaysian time, keeping its memory between runs."""
    def __init__(self):
        self.state = {}

    def at(self, clock, *found, status=200, waiting=None, unknown=(), prices=GOOD, day=14):
        hour, minute = map(int, clock.split(':'))
        now = datetime(2026, 12, day, hour, minute, tzinfo=MYT)
        if prices is GOOD:
            prices = price_file(now, 5, 5)
        data = {'notices': list(found), 'unknown': list(unknown), 'waiting': waiting}
        self.state, out = script.step(json.loads(json.dumps(self.state)), now, status,
                                      data if status == 200 else None, prices)
        return out


def price_file(now, shopee, lazada):
    return {'lazada_generated_at': (now - timedelta(hours=lazada)).isoformat(),
            'models': [{'shop': 'shopee', 'priceCheckedAt': (now - timedelta(hours=h)).isoformat()}
                       for h in (shopee + 20, shopee)] + [{'shop': 'lazada'}]}


@pytest.fixture
def bot():
    b = Bot()
    assert b.at('08:00') == ['OpenBot sudah bersambung dengan SiswaSpecs.']
    return b


def test_first_run_is_one_summary():
    b = Bot()
    out = b.at('10:00', note('a'), LOW, waiting='1 post dilaporkan')
    assert out == ['OpenBot sudah bersambung dengan SiswaSpecs.',
                   'Masih menunggu: 1 post dilaporkan. Buka admin: https://siswaspecs.com/admin',
                   'Amaran belum selesai: Baki rendah.']
    assert b.at('10:15', note('a'), LOW, waiting='1 post dilaporkan') == []


def test_first_run_with_a_dead_api():
    b = Bot()
    assert b.at('10:00', status=0) == []
    assert b.at('10:15', status=0) == ['API SiswaSpecs tak menjawab.']
    assert b.at('10:30', note('a'))[0] == 'OpenBot sudah bersambung dengan SiswaSpecs.'
    assert b.at('10:45', note('a')) == []


def test_once_only(bot):
    assert bot.at('10:00', note('a')) == ['text a']
    assert bot.at('10:15', note('a'), note('b')) == ['text b']
    assert bot.at('10:30') == []
    assert bot.at('10:45', note('a')) == []  # an application put back: not news


def test_quiet_hours(bot):
    assert bot.at('22:59', note('a')) == ['text a']
    assert bot.at('23:00', note('a'), note('b'), note('c')) == []
    assert bot.at('03:00', note('b'), note('c'), DOWN, day=15) == ['Tanya tak berfungsi. Semak.']
    assert bot.at('06:59', note('b'), DOWN, day=15) == []
    assert bot.at('07:00', note('b'), DOWN, day=15) == ['text b']  # c was handled in the night
    assert bot.at('07:15', note('b'), DOWN, day=15) == []


def test_alert_that_came_and_went_in_the_night(bot):
    assert bot.at('23:30', LOW) == []
    assert bot.at('02:00', day=15) == []
    assert bot.at('07:00', day=15) == []


def test_recovery(bot):
    assert bot.at('10:00', LOW) == ['Baki rendah. Semak.']
    assert bot.at('10:15') == ['Sudah pulih: Baki rendah.']
    assert bot.at('10:30', LOW) == ['Baki rendah. Semak.']  # it can come back
    assert bot.at('23:30') == []
    assert bot.at('07:00', day=15) == ['Sudah pulih: Baki rendah.']
    assert bot.at('02:00', DOWN, day=16) == ['Tanya tak berfungsi. Semak.']
    assert bot.at('02:15', day=16) == ['Sudah pulih: Tanya tak berfungsi.']


def test_worse_is_not_a_recovery(bot):
    bot.at('10:00', LOW)
    assert bot.at('10:15', VERY) == ['Baki hampir habis. Semak.']
    assert bot.at('10:30', DOWN) == ['Tanya tak berfungsi. Semak.']
    assert bot.at('10:45', LOW) == ['Sudah pulih: Tanya tak berfungsi.', 'Baki rendah. Semak.']


def test_unknown_is_not_a_recovery(bot):
    bot.at('10:00', DOWN)
    assert bot.at('10:15', unknown=['tanya-down']) == []
    assert bot.at('10:30', DOWN) == []
    assert bot.at('10:45', status=0) == []
    assert bot.at('11:00') == ['Sudah pulih: Tanya tak berfungsi.']


def test_api_down_twice(bot):
    assert bot.at('02:00', status=0) == []
    assert bot.at('02:15') == []
    assert bot.at('02:30', status=502) == []
    assert bot.at('02:45', status=0) == ['API SiswaSpecs tak menjawab.']
    assert bot.at('03:00', status=0) == []
    assert bot.at('03:15') == ['Sudah pulih: API SiswaSpecs menjawab semula.']
    assert bot.at('03:30', status=503) == bot.at('03:31') == []
    bot.at('04:00', status=503)
    assert bot.at('04:15', status=503) == ['Database SiswaSpecs tak menjawab.']


def test_key_refused_once_and_busy(bot):
    assert bot.at('10:00', status=429) == []
    [said] = bot.at('10:15', status=401)
    assert 'menolak kunci' in said
    assert bot.at('10:30', status=401) == []
    assert bot.at('10:45', note('a')) == ['text a']
    assert len(bot.at('11:00', status=401)) == 1


def test_morning_summary(bot):
    waits = '2 post dilaporkan'
    assert bot.at('08:59', note('a'), waiting=waits, day=15) == ['text a']
    assert bot.at('09:00', note('a'), waiting=waits, day=15) == [
        f'Masih menunggu: {waits}. Buka admin: https://siswaspecs.com/admin']
    assert bot.at('09:15', note('a'), waiting=waits, day=15) == []
    assert bot.at('09:00', day=16) == []  # nothing waiting
    assert bot.at('12:00', waiting=waits, day=16) == []
    assert bot.at('09:00', status=0, day=17) == []
    assert len(bot.at('09:15', waiting=waits, day=17)) == 1  # late, but it comes


def test_late_prices(bot):
    now = datetime(2026, 12, 14, 10, 0, tzinfo=MYT)
    assert late_prices(price_file(now, 30, 36), now) == ([], [])
    assert bot.at('10:00', prices=price_file(now, 31, 37)) == [
        'Harga Shopee lambat dikemas kini: 31 jam lalu. Semak GitHub Actions.',
        'Harga Lazada lambat dikemas kini: 37 jam lalu. Semak GitHub Actions.']
    assert bot.at('10:15', prices=None) == []
    assert bot.at('10:30', prices={'models': 'x'}) == []
    assert bot.at('10:45') == ['Sudah pulih: Harga Shopee lambat dikemas kini.',
                               'Sudah pulih: Harga Lazada lambat dikemas kini.']


def test_memory_is_kept_60_days(bot):
    bot.at('10:00', note('a'))
    later = datetime(2027, 2, 20, 10, 0, tzinfo=MYT)
    state, _ = script.step(bot.state, later, 200, {'notices': [], 'waiting': None}, None)
    assert state['sent'] == {}


@pytest.fixture
def files(tmp_path, monkeypatch):
    key, state = tmp_path / 'key', tmp_path / 'state.json'
    key.write_text(' ssb_test\n')
    calls = []

    def fetch(url, key=None):
        calls.append((url, key))
        return (200, {'notices': [], 'waiting': None}) if key else (0, None)
    monkeypatch.setattr(script, 'fetch', fetch)
    return ['--key-file', str(key), '--state', str(state)], state, calls


def test_whole_run(files, capsys):
    argv, state, calls = files
    script.main(argv)
    assert capsys.readouterr().out == 'OpenBot sudah bersambung dengan SiswaSpecs.\n'
    script.main(argv)
    assert capsys.readouterr().out == ''
    assert calls[:2] == [(script.API, 'ssb_test'), (script.PRICES, None)]  # the key goes to the API only
    assert 'ssb_test' not in state.read_text()
    state.write_text('{broken')
    script.main(argv)
    assert 'bersambung' in capsys.readouterr().out


def test_no_key(monkeypatch):
    monkeypatch.delenv('SISWASPECS_BOT_KEY', raising=False)
    with pytest.raises(SystemExit):
        script.main([])


def test_memory_cannot_be_saved(files, monkeypatch, capsys):
    def full(*_):
        raise OSError('disk full')
    monkeypatch.setattr(script, 'save', full)
    with pytest.raises(OSError):
        script.main(files[0])
    assert capsys.readouterr().out == ''
