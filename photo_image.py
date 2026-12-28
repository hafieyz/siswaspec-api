"""Turn an uploaded picture into clean copies. No files, no network.

The upload is untrusted. Only JPEG, PNG and WebP are opened, the size in
pixels is checked before anything is decoded, and every copy is drawn
afresh, so nothing hidden in the upload (location, comments, extra bytes)
survives.
"""
import io

from PIL import Image, ImageOps

MAX_BYTES = 3_000_000  # the site sends at most 1,600px, well under this
MAX_PIXELS = 12_000_000
# A normal progressive JPEG has about 10 scans. A crafted one can hold 100,000
# near-empty ones, each a full pass over the picture: minutes of CPU.
MAX_JPEG_SCANS = 100
FULL_SIDE = 1600
CARD_SIDE = 800
PAGE_SIDE = 4000  # an SSM certificate: small print, sometimes two pages under each other
QUALITY = 80


class BadPhoto(ValueError):
    """Not a picture we accept."""


def _copy(picture: Image.Image, side: int) -> bytes:
    scale = min(1, side / max(picture.size))
    size = tuple(max(1, round(n * scale)) for n in picture.size)
    small = picture if size == picture.size else picture.resize(size, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    small.save(out, 'WEBP', quality=QUALITY)
    return out.getvalue()


def _open(data: bytes) -> Image.Image:
    if data[:2] == b'\xff\xd8' and data.count(b'\xff\xda') > MAX_JPEG_SCANS:
        raise BadPhoto('too many scans')
    try:
        with Image.open(io.BytesIO(data), formats=['JPEG', 'PNG', 'WEBP']) as source:
            if source.width * source.height > MAX_PIXELS:
                raise BadPhoto('too many pixels')
            upright = ImageOps.exif_transpose(source).convert('RGBA')
        # A new picture holds only pixels: no metadata to carry over.
        picture = Image.new('RGB', upright.size, 'white')
        picture.paste(upright, mask=upright.getchannel('A'))
        return picture
    except BadPhoto:
        raise
    except Exception as exc:  # Pillow raises many kinds for a broken file
        raise BadPhoto('not a readable picture') from exc


def clean(data: bytes) -> tuple[bytes, bytes]:
    """(full, card): WebP copies at most 1,600px and 800px on the long side."""
    picture = _open(data)
    return _copy(picture, FULL_SIDE), _copy(picture, CARD_SIDE)


def clean_page(data: bytes) -> bytes:
    """One WebP copy, large enough to read a certificate."""
    return _copy(_open(data), PAGE_SIDE)
