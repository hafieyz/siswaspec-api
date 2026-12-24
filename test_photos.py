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
