# Delete hidden posts: plan

**Goal:** the owner can delete a hidden post for good.
**Spec:** docs/superpowers/specs/2026-12-25-delete-hidden-posts-design.md
**Constraints:** one small migration for the log, run before the merge; seed rows never listed or changed; the API ships first.

1. **API (this repo).** `admin.py`: `answers` and `hasPhoto` in every row of
   `GET /admin-api/posts`; `POST /admin-api/posts/{kind}/{post_id}/delete`.
   `photos.py`: `having(conn, ids) -> set[str]`, empty when the table is missing.
   Tests in `test_admin.py` (rows, 404, 409, guards, log) and `test_photos.py`
   (photo removed first, bucket down, photos off, no table).
2. **Page (site repo).** `admin.js`: on Hidden, Delete with a confirmation in the
   card, "Hidden by N reports" and Keep hidden. `admin-log.js`: the sentences.
   Shown only when the API sends `answers`. Tests in `tests/browser/admin.cjs`.

**Review focus:** a photo uploaded between the photo and the row being deleted; a
post shown again while the confirmation is open; two taps on Delete for good; a
seed answer under a visitor's question; a post on Latest after it was deleted.
