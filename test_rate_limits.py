"""Rate limits cover a kind of action, not one web address. A limit counted per
URL gave every review its own allowance, so the caps for everyone were not caps
for everyone. Run through dev/test-local.sh, never against production.

Nothing is saved: unknown ids answer 404, and the honeypot is dropped."""
import importlib
import sys

import pytest
from fastapi.testclient import TestClient

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import close_pool  # noqa: F401

BOT = {'website': 'bot'}
ANSWER = {'answerBody': 'B', 'answeredBy': 'A', **BOT}
QUESTION = {'questionTitle': 'T', 'questionBody': 'B', 'askedBy': 'A', **BOT}
REVIEW = {'name': 'A', 'university': 'U', 'course': 'C', 'courseCategory': 'CS',
          'laptopBrand': 'Acer', 'laptopModel': 'Swift', 'ramGb': 16, 'storageGb': 512,
          'priceRm': 3000, 'rating': 4, 'reviewText': 'Bagus.', **BOT}

HELPFUL = ('post', '/api/submissions/x{}/helpful', None, 404)
REPORTS = [('post', p, None, 404) for p in (
    '/api/submissions/x{}/report', '/api/qa/x{}/report', '/api/qa/answers/x{}/report')]
ANSWERS = ('post', '/api/qa/x{}/answers', ANSWER, 201)
UPLOAD = ('post', '/api/submissions/x{}/photo', None, 503)  # no bucket in tests
VIEW = ('get', '/api/submissions/x{}/photo', None, 404)


@pytest.fixture
def app_with(monkeypatch):
    """A fresh main with small limits; the shared one is put back after."""
    kept = sys.modules['main']

    def build(**limits):
        for name, value in limits.items():
            monkeypatch.setenv(f'SISWASPEC_{name}_LIMIT', value)
        sys.modules.pop('main')
        return TestClient(importlib.import_module('main').app)
    yield build
    sys.modules['main'] = kept


def send(client, route, i, ip):
    method, path, body, _ = route
    return client.request(method, path.format(i), json=body,
                          headers={'X-Forwarded-For': ip}).status_code


@pytest.mark.parametrize('kind, routes', [
    ('VOTE', [HELPFUL]), ('REPORT', REPORTS), ('WRITE', [ANSWERS]),
    ('PHOTO', [UPLOAD]), ('PHOTO_READ', [VIEW]),
], ids=['votes', 'reports', 'answers', 'uploads', 'views'])
def test_one_visitor_across_posts(app_with, kind, routes):
    client = app_with(**{kind: '3/minute'})
    ok = routes[0][3]
    got = [send(client, routes[i % len(routes)], i, '192.0.2.1') for i in range(5)]
    assert got == [ok] * 3 + [429] * 2
    assert send(client, routes[0], 9, '192.0.2.2') == ok  # another visitor is not held up


@pytest.mark.parametrize('kind, routes', [
    ('GLOBAL_VOTE', [HELPFUL]), ('GLOBAL_REPORT', REPORTS), ('GLOBAL_PHOTO', [UPLOAD]),
    ('GLOBAL_WRITE', [ANSWERS, ('post', '/api/qa/questions', QUESTION, 201),
                      ('post', '/api/submissions', REVIEW, 201)]),
], ids=['votes', 'reports', 'uploads', 'writes'])
def test_everyone_together_across_posts(app_with, kind, routes):
    client = app_with(**{kind: '3/minute'})
    ok = routes[0][3]
    got = [send(client, routes[i % len(routes)], i, f'198.51.100.{i}') for i in range(5)]
    assert got == [ok] * 3 + [429] * 2


def test_a_refused_visitor_costs_others_nothing(app_with):
    client = app_with(VOTE='2/minute', GLOBAL_VOTE='4/minute')
    assert [send(client, HELPFUL, i, '192.0.2.1') for i in range(6)] == [404] * 2 + [429] * 4
    assert [send(client, HELPFUL, i, '192.0.2.2') for i in range(2)] == [404] * 2


def test_kinds_do_not_use_up_each_other(app_with):
    client = app_with(VOTE='1/minute', REPORT='1/minute', WRITE='1/minute')
    for route in (HELPFUL, REPORTS[0], ANSWERS, ('post', '/api/qa/questions', QUESTION, 201)):
        assert send(client, route, 1, '192.0.2.1') == route[3]
