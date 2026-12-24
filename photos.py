"""Photos on reviews: upload codes, storing, and who may see one.

Rules (site repo, docs/superpowers/specs/2026-12-24-review-photos-design.md):
  * Only the browser that has just posted a review can add its photo. The
    reply to a new review carries a one-time code; its hash is kept 30 minutes.
  * A photo waits ('pending') until the owner approves it. The public sees it
    only while the photo AND its review are approved.
  * With photos off, or the migration not run, reviews work as before.
"""
import hashlib
import hmac
import logging
import secrets
import threading

import psycopg

import db
import photo_image
import photo_store

log = logging.getLogger('siswaspec')

CODE_MINUTES = 30
WAITING_MAX = 200

# Decoding a large picture takes tens of MB; two at a time is plenty.
_cleaning = threading.Semaphore(2)


class BadCode(Exception):
    """No such code for this review, or it was used or has expired."""


class Paused(Exception):
    """Too many photos are waiting for the owner."""


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def keys(file_key: str) -> dict[str, str]:
    return {size: f'reviews/{file_key}-{size}.webp' for size in ('full', 'card')}


def issue_code(submission_id: str) -> str | None:
    """A one-time upload code for a review just saved, or None. Never raises
    for a database problem: the review is already posted."""
    if not photo_store.enabled():
        return None
    code = secrets.token_urlsafe(32)
    try:
        with db.pool().connection() as conn:
            conn.execute('delete from photo_upload_codes where expires_at < now()')
            conn.execute(
                'insert into photo_upload_codes (submission_id, code_hash, expires_at) '
                'values (%s, %s, now() + make_interval(mins => %s))',
                (submission_id, _hash(code), CODE_MINUTES))
    except psycopg.Error:
        log.exception('photos: no upload code; has migrations/2026-12-24_review_photos.sql run?')
        return None
    return code


def _check(submission_id: str, code: str) -> None:
    with db.pool().connection() as conn:
        waiting = conn.execute(
            "select count(*) as n from submission_photos where status = 'pending'").fetchone()['n']
        row = conn.execute(
            'select code_hash from photo_upload_codes '
            'where submission_id = %s and expires_at > now()', (submission_id,)).fetchone()
    if row is None or not hmac.compare_digest(row['code_hash'], _hash(code)):
        raise BadCode
    if waiting >= WAITING_MAX:
        raise Paused


def save(submission_id: str, code: str, data: bytes) -> None:
    """Clean and store one photo as 'pending'. The code is spent only when
    everything else has worked, so a failed upload can be tried again."""
    _check(submission_id, code)
    with _cleaning:
        full, card = photo_image.clean(data)
    file_key = secrets.token_hex(16)
    names = keys(file_key)
    saved = False
    try:
        photo_store.put(names['full'], full)
        photo_store.put(names['card'], card)
        with db.pool().connection() as conn:
            # Of two uploads at once, only one gets a row back.
            if conn.execute(
                    'delete from photo_upload_codes where submission_id = %s and code_hash = %s '
                    'returning 1', (submission_id, _hash(code))).fetchone() is None:
                raise BadCode
            conn.execute('insert into submission_photos (submission_id, file_key) '
                         'values (%s, %s)', (submission_id, file_key))
        saved = True
    finally:
        if not saved:
            try:
                photo_store.delete(list(names.values()))
            except photo_store.StoreDown:
                log.warning('photos: unused files left in the bucket: %s', file_key)


def public_url(submission_id: str, size: str) -> str | None:
    """A short-lived link, only while the photo and its review are approved."""
    if not photo_store.enabled():
        return None
    try:
        with db.pool().connection() as conn:
            row = conn.execute(
                'select p.file_key from submission_photos p '
                'join laptop_submissions s on s.id = p.submission_id '
                "where p.submission_id = %s and p.status = 'approved' "
                "and s.status = 'approved' and not s.is_seed", (submission_id,)).fetchone()
    except psycopg.errors.UndefinedTable:
        return None
    return photo_store.signed_url(keys(row['file_key'])[size]) if row else None
