"""Photos on reviews: cleaning, bucket, upload, viewing, admin. Run through
dev/test-local.sh, never against production. The bucket is always fake."""
import io
import os
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image

import test_admin  # noqa: F401  sets the env defaults before main is imported
from test_admin import H, client, env, password_hash, posts, signed_in  # noqa: F401
import photo_image
from photo_image import BadPhoto, clean


# ---------------------------------------------------------------- cleaning ---
def encode(im, fmt='JPEG', **kw):
    out = io.BytesIO()
    im.save(out, fmt, **kw)
    return out.getvalue()


def jpeg(w, h, **kw):
    return encode(Image.new('RGB', (w, h), (180, 90, 40)), **kw)


def opened(data):
    return Image.open(io.BytesIO(data))


def test_clean_sizes():
    full, card = clean(jpeg(3000, 2000))
    assert opened(full).size == (1600, 1067) and opened(card).size == (800, 533)
    assert opened(full).format == opened(card).format == 'WEBP'


def test_small_not_enlarged():
    full, card = clean(jpeg(600, 400))
    assert opened(full).size == opened(card).size == (600, 400)


def test_very_long_picture_keeps_a_pixel():
    full, card = clean(jpeg(4000, 1))
    assert opened(full).size == (1600, 1) and opened(card).size == (800, 1)


def test_location_removed():
    exif = Image.Exif()
    exif[0x010E] = 'SECRETGPS'  # ImageDescription
    exif.get_ifd(0x8825).update({1: 'N', 2: (3.0, 8.0, 20.0), 3: 'E', 4: (101.0, 41.0, 12.0)})
    dirty = jpeg(300, 200, exif=exif, comment=b'SECRETGPS')
    assert b'SECRETGPS' in dirty and opened(dirty).getexif().get_ifd(0x8825)
    for out in clean(dirty):
        assert not opened(out).getexif() and b'SECRETGPS' not in out
        assert not {'exif', 'xmp', 'icc_profile', 'comment'} & set(opened(out).info)


def test_sideways_turned():
    exif = Image.Exif()
    exif[0x0112] = 6
    assert opened(clean(jpeg(400, 300, exif=exif))[0]).size == (300, 400)


def test_png_and_webp_accepted():
    clear = encode(Image.new('RGBA', (50, 40), (0, 0, 0, 0)), 'PNG')
    out = opened(clean(clear)[0])
    assert out.mode == 'RGB' and min(out.getpixel((25, 20))) > 245  # clear becomes white
    assert opened(clean(encode(Image.new('P', (50, 40)), 'PNG'))[0]).size == (50, 40)
    assert opened(clean(encode(Image.new('RGB', (50, 40)), 'WEBP'))[0]).size == (50, 40)


@pytest.mark.parametrize('data', [
    b'', b'<svg xmlns="http://www.w3.org/2000/svg"/>', b'<html><script>1</script>',
    jpeg(100, 100)[:200], encode(Image.new('P', (20, 20)), 'GIF'),
], ids=['empty', 'svg', 'html', 'cut', 'gif'])
def test_not_a_photo(data):
    with pytest.raises(BadPhoto):
        clean(data)


def test_jpeg_with_endless_scans_refused():
    # A 3 MB file with 100,000 near-empty scans took 99 s of CPU to decode.
    good = jpeg(64, 64, progressive=True)
    assert opened(clean(good)[0]).size == (64, 64)
    last = good.rindex(b'\xff\xda')
    with pytest.raises(BadPhoto):
        clean(good[:-2] + good[last:-2] * 200 + good[-2:])


def test_too_many_pixels_refused_before_decoding(monkeypatch):
    data = encode(Image.new('L', (4000, 3001)), 'PNG')
    monkeypatch.setattr(Image.Image, 'load', lambda self: pytest.fail('decoded'))
    with pytest.raises(BadPhoto):
        clean(data)
    assert photo_image.MAX_PIXELS == 12_000_000 and photo_image.MAX_BYTES == 3_000_000


# ------------------------------------------------------------------ bucket ---
import photo_store  # noqa: E402

BUCKET_ENV = {
    'PHOTO_BUCKET': 'photos-x1', 'PHOTO_ENDPOINT': 'https://t3.storageapi.dev',
    'PHOTO_REGION': 'auto', 'PHOTO_ACCESS_KEY_ID': 'made-up-id',
    'PHOTO_SECRET_ACCESS_KEY': 'made-up-secret',
}


@pytest.fixture
def bucket_env(monkeypatch):
    for name, value in BUCKET_ENV.items():
        monkeypatch.setenv(name, value)


def test_enabled_needs_all_five(monkeypatch, bucket_env):
    assert photo_store.enabled()
    for name, value in BUCKET_ENV.items():
        monkeypatch.setenv(name, '')
        assert not photo_store.enabled()
        monkeypatch.setenv(name, value)
    assert photo_store.enabled()


def test_signed_url_host_and_life(bucket_env):
    url = urlsplit(photo_store.signed_url('reviews/a-card.webp'))
    assert (url.scheme, url.netloc, url.path) == (
        'https', 'photos-x1.t3.storageapi.dev', '/reviews/a-card.webp')
    query = parse_qs(url.query)
    assert query['X-Amz-Expires'] == ['600']
    assert query['X-Amz-Algorithm'] == ['AWS4-HMAC-SHA256']
    assert 'made-up-secret' not in url.query


def test_client_is_reused_until_a_setting_changes(monkeypatch, bucket_env):
    first = photo_store._client()  # building one takes about 45 ms
    assert photo_store._client() is first
    monkeypatch.setenv('PHOTO_ACCESS_KEY_ID', 'rotated-id')
    assert photo_store._client() is not first


class StubClient:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    def _call(self, name, kw):
        self.calls.append((name, kw))
        if self.error:
            raise self.error

    def put_object(self, **kw):
        self._call('put', kw)

    def delete_object(self, **kw):
        self._call('delete', kw)


def test_put_and_delete(monkeypatch, bucket_env):
    stub = StubClient()
    monkeypatch.setattr(photo_store, '_client', lambda: stub)
    photo_store.put('reviews/a-full.webp', b'x')
    photo_store.delete(['reviews/a-full.webp', 'reviews/a-card.webp'])
    assert stub.calls == [
        ('put', {'Bucket': 'photos-x1', 'Key': 'reviews/a-full.webp', 'Body': b'x',
                 'ContentType': 'image/webp'}),
        ('delete', {'Bucket': 'photos-x1', 'Key': 'reviews/a-full.webp'}),
        ('delete', {'Bucket': 'photos-x1', 'Key': 'reviews/a-card.webp'}),
    ]


def test_errors_become_store_down(monkeypatch, bucket_env):
    from botocore.exceptions import ClientError, EndpointConnectionError
    for error in (EndpointConnectionError(endpoint_url='x'),
                  ClientError({'Error': {'Code': 'AccessDenied'}}, 'PutObject')):
        monkeypatch.setattr(photo_store, '_client', lambda e=error: StubClient(e))
        with pytest.raises(photo_store.StoreDown):
            photo_store.put('reviews/a-full.webp', b'x')
        with pytest.raises(photo_store.StoreDown):
            photo_store.delete(['reviews/a-full.webp'])


# --------------------------------------------------------- upload and view ---
import subprocess  # noqa: E402
import sys  # noqa: E402

import db  # noqa: E402
import main  # noqa: E402
import photos  # noqa: E402

REVIEW = {'name': 'Aina', 'university': 'UM', 'course': 'CS', 'courseCategory': 'CS',
          'laptopBrand': 'Acer', 'laptopModel': 'Photo Test', 'ramGb': 16, 'storageGb': 512,
          'priceRm': 3000, 'rating': 4, 'reviewText': 'Bagus.'}


class FakeStore:
    def __init__(self):
        self.files, self.down, self.fail_after = {}, False, None

    def put(self, key, data):
        if self.down or (self.fail_after is not None and len(self.files) >= self.fail_after):
            raise photo_store.StoreDown('put failed')
        self.files[key] = data

    def delete(self, keys):
        if self.down:
            raise photo_store.StoreDown('delete failed')
        for key in keys:
            self.files.pop(key, None)

    def signed_url(self, key):
        return f'https://bucket.test/{key}?signed'


@pytest.fixture
def store(monkeypatch, bucket_env):
    fake = FakeStore()
    for name in ('put', 'delete', 'signed_url'):
        monkeypatch.setattr(photo_store, name, getattr(fake, name))
    yield fake
    run("delete from laptop_submissions where laptop_model = 'Photo Test'")


def run(sql, *args):
    with db.pool().connection() as conn:
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else None


def post_review(client):
    r = client.post('/api/submissions', json=REVIEW)
    assert r.status_code == 201
    return r.json()['id'], r.json().get('photoCode')


def upload(client, sid, code, data=None):
    headers = {'Content-Type': 'image/jpeg'}
    if code is not None:
        headers['X-Photo-Code'] = code
    return client.post(f'/api/submissions/{sid}/photo', headers=headers,
                       content=jpeg(900, 600) if data is None else data)


def view(client, sid, size='card'):
    return client.get(f'/api/submissions/{sid}/photo', params={'size': size},
                      follow_redirects=False)


def listed_review(client, sid):
    return next((s for s in client.get('/api/submissions').json() if s['id'] == sid), None)


def approve(sid):  # as the admin route does
    run("update submission_photos set status = 'approved', approved_at = now() where submission_id = %s", sid)


def test_review_reply_has_code_only_when_on(client, store, monkeypatch):
    assert len(post_review(client)[1]) >= 32
    r = client.post('/api/submissions', json={**REVIEW, 'website': 'bot'})
    assert r.status_code == 201 and 'photoCode' not in r.json()
    monkeypatch.setenv('PHOTO_BUCKET', '')
    assert post_review(client)[1] is None


def test_upload_waits_for_approval(client, store):
    sid, code = post_review(client)
    r = upload(client, sid, code)
    assert (r.status_code, r.json()) == (201, {'accepted': True})
    assert sorted(k.rsplit('-', 1)[1] for k in store.files) == ['card.webp', 'full.webp']
    assert listed_review(client, sid)['hasPhoto'] is False
    assert view(client, sid).status_code == 404
    assert code not in str(run('select * from photo_upload_codes'))


def test_code_rules(client, store):
    sid, code = post_review(client)
    _, other = post_review(client)
    for bad in (None, '', 'wrong', other, 'é' * 5):
        headers = {} if bad is None else {'X-Photo-Code': bad.encode('latin-1')}
        r = client.post(f'/api/submissions/{sid}/photo', headers=headers, content=jpeg(9, 9))
        assert r.status_code == 403, bad
    run("update photo_upload_codes set expires_at = expires_at - interval '31 minutes'")
    assert upload(client, sid, code).status_code == 403
    assert upload(client, 'nope', code).status_code == 403
    assert store.files == {}


def test_failed_upload_keeps_code(client, store):
    sid, code = post_review(client)
    assert upload(client, sid, code, b'<svg/>').status_code == 422
    assert upload(client, sid, code).status_code == 201


def test_same_upload_twice(client, store):
    sid, code = post_review(client)
    assert [upload(client, sid, code).status_code for _ in range(2)] == [201, 403]
    assert len(store.files) == 2
    assert len(run('select 1 from submission_photos where submission_id = %s', sid)) == 1


def test_two_uploads_at_once(client, store, monkeypatch):
    sid, code = post_review(client)
    barrier, real = threading.Barrier(2, timeout=10), photo_image.clean

    def together(data):
        barrier.wait()  # both have passed the code check by now
        return real(data)
    monkeypatch.setattr(photo_image, 'clean', together)
    results = []

    def one():
        try:
            photos.save(sid, code, jpeg(90, 60))
            results.append('saved')
        except photos.BadCode:
            results.append('refused')
    threads = [threading.Thread(target=one) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ['refused', 'saved']
    key = run('select file_key from submission_photos where submission_id = %s', sid)[0]['file_key']
    assert sorted(store.files) == [f'reviews/{key}-card.webp', f'reviews/{key}-full.webp']


def test_too_big_413(client, store):
    sid, code = post_review(client)
    assert upload(client, sid, code, b'x' * 3_000_001).status_code == 413

    def endless():  # no Content-Length: must stop reading at the cap
        for _ in range(8):
            yield b'x' * 500_000
    assert upload(client, sid, code, endless()).status_code == 413
    assert upload(client, sid, code).status_code == 201


def test_bucket_down_503_keeps_code(client, store):
    sid, code = post_review(client)
    store.down = True
    assert upload(client, sid, code).status_code == 503
    store.down, store.fail_after = False, 1  # the second file fails
    assert upload(client, sid, code).status_code == 503
    assert store.files == {}
    store.fail_after = None
    assert upload(client, sid, code).status_code == 201


def test_paused_when_too_many_wait(client, store, monkeypatch):
    assert photos.WAITING_MAX == 200
    monkeypatch.setattr(photos, 'WAITING_MAX', 1)
    first, second = post_review(client), post_review(client)
    assert upload(client, *first).status_code == 201
    r = upload(client, *second)
    assert (r.status_code, r.json()['detail']) == (503, 'photos are paused')
    assert post_review(client)[0]
    approve(first[0])
    assert upload(client, *second).status_code == 201


def test_public_needs_both_approved(client, store):
    sid, code = post_review(client)
    upload(client, sid, code)
    approve(sid)
    assert view(client, sid).status_code == 302 and listed_review(client, sid)['hasPhoto'] is True
    run("update laptop_submissions set status = 'pending' where id = %s", sid)
    assert view(client, sid).status_code == 404 and listed_review(client, sid) is None
    run("update laptop_submissions set status = 'approved' where id = %s", sid)
    assert view(client, sid).status_code == 302
    run("update submission_photos set status = 'deleting' where submission_id = %s", sid)
    assert view(client, sid).status_code == 404 and listed_review(client, sid)['hasPhoto'] is False


def test_redirect_headers(client, store):
    sid, code = post_review(client)
    upload(client, sid, code)
    approve(sid)
    for size in ('card', 'full'):
        r = view(client, sid, size)
        assert r.headers['cache-control'] == 'private, max-age=300'
        assert r.headers['location'].startswith('https://bucket.test/reviews/')
        assert r.headers['location'].endswith(f'-{size}.webp?signed')
    assert view(client, sid, 'huge').status_code == 422


def test_code_never_listed(client, store):
    _, code = post_review(client)
    text = client.get('/api/submissions').text
    assert 'photoCode' not in text and code not in text


def test_off_or_no_tables(client, store, monkeypatch):
    sid, code = post_review(client)
    upload(client, sid, code)
    approve(sid)
    monkeypatch.setenv('PHOTO_BUCKET', '')
    assert listed_review(client, sid)['hasPhoto'] is False
    assert view(client, sid).status_code == 404 and upload(client, sid, code).status_code == 503
    monkeypatch.setenv('PHOTO_BUCKET', 'photos-x1')
    run('alter table submission_photos rename to sp_away')
    run('alter table photo_upload_codes rename to puc_away')
    try:
        assert listed_review(client, sid)['hasPhoto'] is False
        new, no_code = post_review(client)
        assert no_code is None and listed_review(client, new)
        assert upload(client, new, 'x').status_code == 503
        assert view(client, sid).status_code == 404
    finally:
        run('alter table sp_away rename to submission_photos')
        run('alter table puc_away rename to photo_upload_codes')


def test_default_limits():
    # A fresh process, because the limits are read when main is imported.
    script = (
        'import main\n'
        'from fastapi.testclient import TestClient\n'
        'c = TestClient(main.app)\n'
        'print(main.PHOTO_LIMIT, main.GLOBAL_PHOTO_LIMIT, main.PHOTO_READ_LIMIT)\n'
        "print([c.post('/api/submissions/x/photo', content=b'x').status_code for _ in range(4)])\n"
        'main.db.pool().close()\n')
    clean_env = {k: v for k, v in os.environ.items() if 'PHOTO' not in k}
    out = subprocess.run([sys.executable, '-c', script], env=clean_env, text=True,
                         capture_output=True, timeout=60)
    assert out.stdout.splitlines() == ['3/minute;20/day 30/minute 600/minute',
                                       '[503, 503, 503, 429]'], out.stderr


def test_cors_allows_code_header(client):
    r = client.options('/api/submissions/x/photo', headers={
        'Origin': 'https://siswaspecs.com', 'Access-Control-Request-Method': 'POST',
        'Access-Control-Request-Headers': 'content-type,x-photo-code'})
    assert r.status_code == 200 and 'x-photo-code' in r.headers['access-control-allow-headers'].lower()


# ------------------------------------------------------------------- admin ---
@pytest.fixture
def owner(client, env, store):
    run('truncate admin_log')
    run('update admin_state set failures = 0, locked_until = null, last_step = 0 where id = 1')
    return signed_in(client, env)


def with_photo(client, approved=False):
    sid, code = post_review(client)
    assert upload(client, sid, code).status_code == 201
    if approved:
        approve(sid)
    return sid


def act(client, sid, action, headers=H):
    return client.post(f'/admin-api/photos/{sid}/{action}', headers=headers, json={})


def lists(client):
    r = client.get('/admin-api/photos')
    assert r.status_code == 200
    return {name: [p['submissionId'] for p in rows] for name, rows in r.json().items()}


def last_log(client):
    row = client.get('/admin-api/log').json()[0]
    return row['action'], row['ok'], row['kind'], row['postId']


def test_admin_photos_need_login_and_write_headers(client, env, store):
    sid = with_photo(client)
    assert client.get('/admin-api/photos').status_code == 401
    assert act(client, sid, 'approve').status_code == 401
    assert act(client, sid, 'delete').status_code == 401
    run('update admin_state set last_step = 0 where id = 1')
    signed_in(client, env)
    for headers in ({}, {'X-Admin': '1'}, {'X-Admin': '1', 'Origin': 'https://evil.test'}):
        assert act(client, sid, 'approve', headers).status_code == 403
        assert act(client, sid, 'delete', headers).status_code == 403
    assert len(store.files) == 2 and view(client, sid).status_code == 404


def test_lists_and_order(owner, store):
    a, b, c, d = (with_photo(owner) for _ in range(4))
    for sid, age in ((a, 1), (b, 3), (c, 2), (d, 4)):
        run('update submission_photos set created_at = now() - make_interval(hours => %s) '
            'where submission_id = %s', age, sid)
    run("update submission_photos set status = 'deleting' where submission_id = %s", c)
    assert act(owner, d, 'approve').status_code == 200
    e = with_photo(owner)
    assert act(owner, e, 'approve').status_code == 200
    run("update laptop_submissions set status = 'pending' where id = %s", b)
    assert lists(owner) == {'waiting': [b, c, a], 'approved': [e, d]}
    item = owner.get('/admin-api/photos').json()['waiting'][0]
    assert item.pop('createdAt').endswith('Z')
    assert item.pop('cardUrl').endswith('-card.webp?signed')
    assert item.pop('fullUrl').endswith('-full.webp?signed')
    assert item == {'submissionId': b, 'author': 'Aina', 'title': 'Acer Photo Test',
                    'text': 'Bagus.', 'status': 'pending', 'reviewStatus': 'pending'}


def test_approve_makes_public(owner, store):
    sid = with_photo(owner)
    r = act(owner, sid, 'approve')
    assert (r.status_code, r.json()) == (200, {'status': 'approved'})
    assert view(owner, sid).status_code == 302 and listed_review(owner, sid)['hasPhoto'] is True
    assert last_log(owner) == ('photo-approve', True, 'submission', sid)
    assert act(owner, sid, 'approve').status_code == 404


def test_reject_deletes_for_good(owner, store):
    sid = with_photo(owner)
    r = act(owner, sid, 'delete')
    assert (r.status_code, r.json()) == (200, {'status': 'deleted'})
    assert store.files == {} and lists(owner) == {'waiting': [], 'approved': []}
    assert last_log(owner) == ('photo-reject', True, 'submission', sid)
    assert act(owner, sid, 'delete').status_code == 404


def test_remove_keeps_review(owner, store):
    sid = with_photo(owner, approved=True)
    assert act(owner, sid, 'delete').status_code == 200
    assert store.files == {} and view(owner, sid).status_code == 404
    assert listed_review(owner, sid)['hasPhoto'] is False
    assert last_log(owner) == ('photo-remove', True, 'submission', sid)


def test_bucket_down_during_delete(owner, store):
    sid = with_photo(owner, approved=True)
    store.down = True
    assert act(owner, sid, 'delete').status_code == 503
    assert view(owner, sid).status_code == 404 and listed_review(owner, sid)['hasPhoto'] is False
    assert lists(owner) == {'waiting': [sid], 'approved': []}
    assert last_log(owner) == ('photo-remove', False, 'submission', sid)
    assert act(owner, sid, 'approve').status_code == 404  # no way back to public
    store.down = False
    assert act(owner, sid, 'delete').status_code == 200 and store.files == {}


def test_admin_photos_off_or_no_tables(owner, store, monkeypatch):
    monkeypatch.setenv('PHOTO_BUCKET', '')
    assert owner.get('/admin-api/photos').status_code == 503
    assert act(owner, 'x', 'approve').status_code == act(owner, 'x', 'delete').status_code == 503
    monkeypatch.setenv('PHOTO_BUCKET', 'photos-x1')
    assert act(owner, 'x', 'approve').status_code == act(owner, 'x' * 500, 'delete').status_code == 404
    run('alter table submission_photos rename to sp_away')
    try:
        assert owner.get('/admin-api/photos').status_code == 503
        assert act(owner, 'x', 'delete').status_code == 503
    finally:
        run('alter table sp_away rename to submission_photos')


def delete_review(client, sid):
    return client.post(f'/admin-api/posts/submission/{sid}/delete', headers=H)


def hidden_with_photo(client, approved=True):
    sid = with_photo(client, approved)
    run("update laptop_submissions set status = 'rejected' where id = %s", sid)
    return sid


def hidden_row(client, sid):
    rows = client.get('/admin-api/posts', params={'list': 'hidden'}).json()
    return next((r for r in rows if r['id'] == sid), None)


@pytest.mark.parametrize('approved', [True, False])
def test_delete_review_takes_its_photo(owner, store, approved):
    sid = hidden_with_photo(owner, approved)
    kept = with_photo(owner)
    assert hidden_row(owner, sid)['hasPhoto'] is True
    assert delete_review(owner, sid).status_code == 200
    assert hidden_row(owner, sid) is None and lists(owner) == {'waiting': [kept], 'approved': []}
    assert len(store.files) == 2  # only the other review's photo


def test_delete_review_waits_for_the_bucket(owner, store):
    sid = hidden_with_photo(owner)
    store.down = True
    assert delete_review(owner, sid).status_code == 503
    assert last_log(owner) == ('delete', False, 'submission', sid)
    assert hidden_row(owner, sid)['hasPhoto'] is True and len(store.files) == 2
    store.down = False
    assert delete_review(owner, sid).status_code == 200 and store.files == {}


def test_showing_review_keeps_its_photo(owner, store):
    sid = with_photo(owner, approved=True)
    assert delete_review(owner, sid).status_code == 409
    assert view(owner, sid).status_code == 302 and len(store.files) == 2


def test_photo_sent_while_deleting(owner, store, monkeypatch):
    """A second photo arrives after the first was removed: it goes too."""
    sid = hidden_with_photo(owner)
    real = photos.finish_delete
    sent = []

    def finish(submission_id, file_key):
        real(submission_id, file_key)
        if not sent:
            sent.append(1)
            store.files.update({name: b'x' for name in photos.keys('a' * 32).values()})
            run('insert into submission_photos (submission_id, file_key) values (%s, %s)',
                sid, 'a' * 32)
    monkeypatch.setattr(photos, 'finish_delete', finish)
    assert delete_review(owner, sid).status_code == 200
    assert store.files == {} and hidden_row(owner, sid) is None


def test_delete_review_with_photos_off_or_no_tables(owner, store, monkeypatch):
    sid, plain = hidden_with_photo(owner), post_review(owner)[0]
    bare = post_review(owner)[0]
    run("update laptop_submissions set status = 'rejected' where id = any(%s)", [plain, bare])
    monkeypatch.setenv('PHOTO_BUCKET', '')
    assert delete_review(owner, sid).status_code == 503 and hidden_row(owner, sid)
    assert delete_review(owner, plain).status_code == 200
    monkeypatch.setenv('PHOTO_BUCKET', 'photos-x1')
    run('alter table submission_photos rename to sp_away')
    try:
        assert hidden_row(owner, bare)['hasPhoto'] is False
        assert delete_review(owner, bare).status_code == 200
    finally:
        run('alter table sp_away rename to submission_photos')


# ------------------------------------------------------- hostile uploads ---
import asyncio  # noqa: E402

import httpx  # noqa: E402


def on_one_loop(work):
    """Run work(http) with every request on one event loop, as in production."""
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url='http://test') as http:
            return await work(http)
    return asyncio.run(go())


def test_stuck_uploads_leave_the_rest_working(client, store, monkeypatch):
    sid, code = post_review(client)
    release, real = threading.Event(), photo_image.clean

    def stuck(data):
        release.wait(20)
        return real(data)
    monkeypatch.setattr(photo_image, 'clean', stuck)

    async def work(http):
        uploads = [asyncio.create_task(http.post(
            f'/api/submissions/{sid}/photo', headers={'X-Photo-Code': code},
            content=jpeg(90, 60))) for _ in range(45)]
        try:
            await asyncio.sleep(1)
            reviews = await asyncio.wait_for(http.get('/api/submissions'), 5)
        finally:
            release.set()
        return reviews.status_code, [r.status_code for r in await asyncio.gather(*uploads)]
    reviews, uploads = on_one_loop(work)
    assert reviews == 200
    assert uploads.count(201) == 1 and uploads.count(503) == 45 - main.PHOTO_QUEUE_MAX
    assert len(store.files) == 2
    assert upload(client, *post_review(client)).status_code == 201  # places were given back


def test_body_not_read_without_a_good_code(client, store):
    sid, _ = post_review(client)
    read = []

    async def body():
        read.append(1)
        yield b'x'
    r = on_one_loop(lambda http: http.post(
        f'/api/submissions/{sid}/photo', headers={'X-Photo-Code': 'wrong'}, content=body()))
    assert r.status_code == 403 and read == []


def test_slow_body_is_cut_off(client, store, monkeypatch):
    sid, code = post_review(client)
    monkeypatch.setattr(main, 'PHOTO_BODY_SECONDS', 0.2, raising=False)

    async def body():
        yield b'x'
        await asyncio.sleep(3)
        yield b'x'
    r = on_one_loop(lambda http: http.post(
        f'/api/submissions/{sid}/photo', headers={'X-Photo-Code': code}, content=body()))
    assert r.status_code == 408
    assert upload(client, sid, code).status_code == 201


def test_dropped_upload_is_not_a_server_error():
    async def gone():
        return {'type': 'http.disconnect'}
    request = main.Request({'type': 'http', 'method': 'POST', 'headers': []}, gone)
    with pytest.raises(main.HTTPException) as error:
        asyncio.run(main.read_capped(request, 10))
    assert error.value.status_code == 400


def test_one_visitor_cannot_use_up_everyones_uploads():
    script = (
        'import main\n'
        'from fastapi.testclient import TestClient\n'
        'c = TestClient(main.app)\n'
        "def post(ip): return c.post('/api/submissions/x/photo', content=b'x', "
        "headers={'X-Forwarded-For': ip}).status_code\n"
        "print([post('203.0.113.1') for _ in range(35)].count(503), post('203.0.113.2'))\n"
        'main.db.pool().close()\n')
    clean_env = {k: v for k, v in os.environ.items() if 'PHOTO' not in k}
    out = subprocess.run([sys.executable, '-c', script], env=clean_env, text=True,
                         capture_output=True, timeout=60)
    assert out.stdout.split() == ['3', '503'], out.stderr
