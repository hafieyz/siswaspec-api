# Delete hidden posts from the admin page

Status: approved 25 Dec 2026. Goes first, before the OpenBot notices.

## Why
The owner can hide a post but never remove it. Hidden is also where a post lands
when 3 different visitors report it (`status = 'pending'`), and nothing there says so.

## What the owner sees (Posts, Hidden tab)
- Every card has **Delete**. It opens a confirmation inside the card: "Delete for
  good? This can't be undone." with **Delete for good** and **Cancel**. A question
  with answers adds "3 answers will be deleted too." A review with a photo adds
  "Its photo will be deleted too."
- One post at a time. No "delete all", and no Delete on the other tabs.
- A post hidden by reports says **Hidden by 3 reports** (the real number) and has
  one more button, **Keep hidden**. Without it such a post could never be marked as
  handled. It calls the existing `hide`, which turns `pending` into `rejected`.
- Log: "You deleted a review". Never the text.

## API
- `POST /admin-api/posts/{kind}/{post_id}/delete`, same guards as `hide`. 200
  `{"deleted": true, "answers": n}`.
- 404 when the post is gone, a seed row or an unknown kind. 409 when it is showing.
- In one transaction: lock the row, check it is still hidden, delete its reports,
  for a question also its answers and their reports, then the post.
- A review's photo goes first, with `photos.start_delete` and `finish_delete`. If
  the bucket cannot be reached: 503, the review stays, the owner tries again.
- `GET /admin-api/posts` gains `answers` (questions) and `hasPhoto` (reviews).
- Log action `delete`, with `not found`, `still showing` or `bucket not reachable`
  as the detail of a failure.
- One small migration, `2026-12-27_delete_posts.sql`: `admin_log` only accepts the
  actions it lists, so `delete` is added. Found while building; the first version of
  this design said there was none.

## Approaches
1. **Delete the rows (chosen).** What was asked for, and personal text really goes.
2. A `deleted` status. Could be undone, but the text stays in the database and
   every query needs the new status. It is Hidden under another name.
3. Delete by itself after 30 days. Less work, but a post could go unread.

## Constraints
No backup exists, so a deleted post is gone. The admin page stays in English. The
API ships before the page; until then the page shows no Delete, because the lists
do not carry the new fields.

## Tests
API: each kind; a question with answers and reports; showing gives 409; seed gives
404; second delete gives 404; bucket down keeps the review; no write header or
session is refused. Page: cancel, confirm, the answer count, a failure message,
Keep hidden, focus after a card goes, 320 px, dark mode, accessibility.
