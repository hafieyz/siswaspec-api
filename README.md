# siswaspec-api

HTTP layer over the SiswaSpecs Postgres on Railway. Exists because a browser
cannot speak the Postgres wire protocol — `fetch()` needs something that speaks
HTTP in front of the database.

Plan: `.hermes/plans/2026-07-29_120430-siswaspec-real-database.md` §5.5

## Why this is a separate repo

The Railway service `siswaspec` (`c13590c1-…`) builds from the **root of
`hafieyz/siswaspec`** with `rootDirectory: null` and `builder: RAILPACK`, and
Netlify serves the same repo. Adding backend files there risks Railpack
re-detecting the repo as a Python app and silently changing what that service
deploys. Keeping the API separate also keeps `deploy_audit.py`'s 3-hop parity
check working unchanged.

## Endpoints

| Method | Path | Auth |
|---|---|---|
| GET | `/health` | none (Railway healthcheck) |
| GET | `/api/submissions` | none |
| GET | `/api/qa` | none |
| GET | `/api/tips` | none |
| GET | `/api/course-requirements` | none |
| POST | `/api/submissions` | none, rate-limited |
| POST | `/api/qa/questions` | none, rate-limited |
| POST | `/api/qa/{id}/answers` | none, rate-limited |
| POST | `/api/submissions/{id}/helpful` | none, rate-limited |
| POST | `/api/submissions/{id}/report` | none, rate-limited ("Laporkan") |
| POST | `/api/submissions/{id}/photo` | one-time code from posting the review, rate-limited |
| GET | `/api/submissions/{id}/photo?size=card\|full` | none; approved photos only |
| POST | `/api/qa/{id}/report` | none, rate-limited |
| POST | `/api/shops/{id}/tap/{kind}` | none, rate-limited; adds one to that shop's total for the day, keeps nothing about the visitor. `directions` and `phone` for every shop; `whatsapp`, `open` and `code` count only for a live partner |
| POST | `/api/partner-applications` | none, rate-limited; the form on Jadi Rakan |
| GET | `/api/partners` | none; live partner cards only, each with its approved branches |
| GET | `/lencana?kedai={id}` | none, rate-limited; the badge for a live partner's own website, empty for any other |
| GET, POST | `/rakan-api/*` | a partner shop's own login, its own page and branches only |
| GET | `/api/partners/{id}/photo/{photo}?size=card\|full` | none; photos on a live card only |
| POST | `/api/qa/answers/{id}/report` | none, rate-limited |
| GET | `/bot-api/notices` | the key of the owner's assistant, rate-limited; reads only |
| GET | `/api/aid` | none; laptop aid the owner approved |
| POST | `/api/aid/{id}/tap/{kind}` | none, rate-limited; `page` or `whatsapp`, one total for each aid and day |
| POST | `/api/aid/{id}/report` | none, rate-limited ("Maklumat salah?"); one for each visitor, hides nothing by itself |
| GET, POST | `/bot-api/aid*` | the assistant's second key, rate-limited; reads the list, sends proposals, reports daily checks |

## Security posture

Writes are **public and rate-limited** (decision Q2 = Option 1). There is no
write token: a token cannot live in browser JS, so requiring one would mean only
the owner could contribute, which defeats a community site.

Defences, all pre-launch rather than post-abuse:

- CORS locked to the site's own origins exactly (siswaspecs.com, www.siswaspecs.com and the old Netlify address), never `*`
- Per-IP rate limit on every POST, keyed off `X-Forwarded-For` (Railway proxies,
  so without this every request looks like it came from the edge and one visitor
  could exhaust everyone's quota)
- Per-IP rate limit on the four `GET /api/...` reads (`/health` is left out for
  Railway's health check). No global read cap: one client could use it up and
  block reads for everyone
- A global cap on writes and on helpful votes that reads no header, so a forged
  `X-Forwarded-For` cannot get past it
- One counted helpful vote per visitor per review per day (held in memory as a
  hash of IP and review id; a repeat gets 200 with the unchanged count)
- Pydantic validation mirroring every DB CHECK
- Honeypot `website` field: filled = silently accepted and dropped. Returning an
  error would teach a bot to omit the field
- `is_seed` and `status` are absent from all input models, so a client cannot
  forge a demo row or self-approve
- Sample rows (`is_seed = true`) are never served: reads, helpful votes and new
  answers act as if they don't exist. They stay in the database
- Parameterised SQL only
- Generic error bodies; tracebacks logged, never serialised

Reads filter `status = 'approved'` **from day one** even though everything
defaults to `approved`. Switching on moderation later is then a default flip, not
a change to the hot read path.

## Environment

| Var | Purpose |
|---|---|
| `DATABASE_URL` | injected on Railway via service reference → `postgres.railway.internal` |
| `SISWASPEC_DSN` | local override, e.g. the TCP proxy URL |
| `SISWASPEC_ALLOWED_ORIGINS` | comma-separated; defaults to siswaspecs.com, www.siswaspecs.com and the old Netlify address |
| `SISWASPEC_WRITE_LIMIT` | per visitor: reviews, questions and answers each, default `5/minute` |
| `SISWASPEC_VOTE_LIMIT` | per visitor, all reviews together, default `30/minute` |
| `SISWASPEC_READ_LIMIT` | per visitor, each `GET /api/...` route, default `120/minute` |
| `SISWASPEC_GLOBAL_WRITE_LIMIT` | all visitors together, default `60/minute` |
| `SISWASPEC_GLOBAL_VOTE_LIMIT` | all visitors together, default `120/minute` |
| `SISWASPEC_REPORT_LIMIT` | per visitor, all posts together, default `10/minute` |
| `SISWASPEC_GLOBAL_REPORT_LIMIT` | all visitors together, default `60/minute` |
| `SISWASPEC_IP_SALT` | long random string for hashing reporters. **Secret.** Without it a random salt is used until the next restart |
| `PHOTO_BUCKET`, `PHOTO_ENDPOINT`, `PHOTO_REGION`, `PHOTO_ACCESS_KEY_ID`, `PHOTO_SECRET_ACCESS_KEY` | the photo bucket. **The last two are secret.** Photos are off unless all five are set |
| `SISWASPEC_PHOTO_LIMIT` | uploads per visitor, default `3/minute;20/day` |
| `SISWASPEC_GLOBAL_PHOTO_LIMIT` | uploads, all visitors together, default `30/minute` |
| `SISWASPEC_PHOTO_READ_LIMIT` | photo views per visitor, default `600/minute` (a campus shares one address) |
| `SISWASPEC_APPLY_LIMIT` | partner applications per visitor, default `3/minute;10/day` |
| `SISWASPEC_RAKAN_LOGIN_LIMIT` | partner shop logins and links per visitor, default `10/minute` |
| `SISWASPEC_RAKAN_FORGOT_LIMIT` | forgotten passwords per visitor, default `3/minute;10/day` |
| `SISWASPEC_RAKAN_WRITE_LIMIT` | changes a partner shop makes, per visitor, default `60/minute` |
| `SISWASPEC_RAKAN_PHOTO_LIMIT` | partner shop photos per visitor, default `10/minute;60/day` |
| `SISWASPEC_RAKAN_CERTIFICATE_LIMIT` | SSM certificates a partner shop sends, per visitor, default `5/minute;20/day` |
| `SISWASPEC_TAP_LIMIT` | taps per visitor, shops and laptop aid each, default `30/minute` |
| `SISWASPEC_AID_REPORT_LIMIT` | "Maklumat salah?" per visitor, default `10/minute` |
| `SISWASPEC_AID_BOT_LIMIT` | the assistant's laptop aid routes, default `60/minute` |
| `SISWASPEC_GLOBAL_APPLY_LIMIT` | partner applications, all visitors together, default `20/minute` |

`docs_url`, `redoc_url` and `openapi_url` are disabled — no schema surface for
a prober to enumerate.

## Local run

```bash
export SISWASPEC_DSN="postgresql://...proxy..."
export SISWASPEC_ALLOWED_ORIGINS="http://localhost:8904"
uvicorn main:app --port 8010
```

## Migrations

SQL files in `migrations/` are applied by hand, once, in date order:

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/<file>.sql
```

Each file is idempotent and runs in a single transaction.

| File | What it does |
|---|---|
| `2026-12-03_course_requirements_v2.sql` | Adds `typical_software`, `supported_os`, `source_urls` to `course_requirements` and 4 new categories (draft: `docs/course-requirements-v2.md`) |
| `2026-12-04_hide_test_entries.sql` | Hides the two test entries made while building the site (a review, a question and its answer) by status; nothing is deleted |
| `2026-12-04_submission_categories_8.sql` | Reviews in all 8 course categories: replaces any CHECK on `course_category` with one that matches `CourseCategory` in `models.py` |
| `2026-12-12_post_reports.sql` | Adds `post_reports` for "Laporkan". The report endpoints answer 503 until it has been run |
| `2026-12-13_admin.sql` | Adds the admin dashboard's tables (login lockout, used codes, action log). See "Admin dashboard" below |
| `2026-12-24_review_photos.sql` | Adds the photo tables and three admin log actions. Photos stay off until it has run and the bucket is connected |
| `2026-12-24_shop_taps.sql` | Adds `shop_taps`, the daily totals for the nearby shops' buttons. The tap endpoint answers 503 until it has been run |
| `2026-12-26_rakan_login.sql` | Adds the partner shops' login, waiting changes, requests and closing dates. The shop routes answer 503 until it has been run |
| `2026-12-26_shop_pin.sql` | Adds the map position to partner applications and address requests. Without it, one that has a position gets 503; the rest works |
| `2026-12-25_rakan_partners.sql` | Adds partner applications, partners and their photos, and the admin log actions for them. The partner routes answer 503 until it has been run |
| `2026-12-28_rakan_no_shop.sql` | Lets a partner shop have no premises: `reach` takes the place of the address and the position. Until it has run, students and shops see no change, but the owner's Rakan changes and requests answer 503 |
| `2026-12-28_bot_key.sql` | Adds the table for OpenBot's key and two admin log actions. The bot routes answer 503 until it has been run |
| `2026-12-28_ssm_certificate.sql` | Adds the SSM certificate of partner shops: the file that waits, the dates of the last check, and five admin log actions. Until it has run, no shop is asked for one and none is needed to publish; the certificate routes answer 503 |
| `2026-12-29_shop_bell.sql` | Adds the bell on a partner shop's page: its notices, the owner's messages, and two admin log actions. Until it has run, no notice is saved and everything else works; the bell's and the messages' routes answer 503 |
| `2026-12-30_shop_links.sql` | Lets `shop_taps` count two more buttons on a partner's card: its website and its social media. Until it has run, those two taps answer 503 and everything else works |
| `2026-12-31_shop_branches.sql` | Adds the branches of partner shops and their photos, one more reason to reject an application, and five admin log actions. Until it has run, no shop has branches and their routes answer 503; everything else works |
| `2027-01-01_laptop_aid.sql` | Adds laptop aid for students: the list, OpenBot's proposals, reports, taps, its second key, and ten admin log actions. Until it has run, the laptop aid routes answer 503 and everything else works |

## Reported posts

A review, question or answer hides itself (status `pending`) when 3
different visitors report it. Each visitor counts once per post and is stored
as a salted hash, never the IP.

See what has been reported, most reported first:

```sql
select r.kind, r.post_id, count(*) as reports, max(r.created_at) as last_report,
       coalesce(s.status, q.status, a.status) as status,
       left(coalesce(s.review_text, q.question_title, a.body), 80) as text
from post_reports r
left join laptop_submissions s on r.kind = 'submission' and s.id = r.post_id
left join qa_questions q on r.kind = 'question' and q.id = r.post_id
left join qa_answers a on r.kind = 'answer' and a.id = r.post_id
group by r.kind, r.post_id, s.status, q.status, a.status, s.review_text, q.question_title, a.body
order by reports desc, last_report desc;
```

Bring a post back (and clear its reports so it can't be re-hidden by the
same three):

```sql
update laptop_submissions set status = 'approved' where id = '<id>';  -- or qa_questions / qa_answers
delete from post_reports where post_id = '<id>';
```

Remove it for good: `update ... set status = 'rejected' where id = '<id>';`

## Admin dashboard

A private page at `siswaspecs.com/admin` for hiding and unhiding posts, and for
deleting hidden ones (for good, with a question's answers and a review's photo). You
sign in with a password and a Google Authenticator code. Until all four
`ADMIN_*` variables are set, every `/admin-api` route answers 503.

First-time setup:

1. **Before merging**, run the migration once in Railway's database:
   `psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/2026-12-13_admin.sql`
2. On your own computer (not a server, not CI), run:
   `node scripts/admin-setup.mjs`
   It asks for a password twice (at least 12 characters, typing is hidden)
   and prints your secrets. It saves nothing to disk.
   - In Google Authenticator, add an account by scanning a QR code or by
     typing the setup key it printed. To see a QR code, you can run the
     `npx qrcode-terminal '<uri>'` line it printed (optional).
   - Save the 10 recovery codes offline (on paper or in a password manager).
     Each one works once, in place of an Authenticator code.
3. In Railway, open the `siswaspec-api` service → Variables, and paste the
   four lines it printed: `ADMIN_PASSWORD_HASH`, `ADMIN_TOTP_SECRET`,
   `ADMIN_RECOVERY_HASHES`, `ADMIN_SESSION_KEY`. Paste them nowhere else:
   never commit them or send them in chat.
4. Sign in at `siswaspecs.com/admin`.

**Reset** (forgot the password, lost the phone, used up the recovery codes):
run the script again and replace **all four** variables in Railway. The old
password, Authenticator entry and recovery codes stop working; delete the
old entry from Google Authenticator.

**Locked out repeatedly**: the lockout is global on purpose (5 wrong tries
locks sign-in for 15 minutes), so anyone who finds `/admin` can keep you out
by guessing every 15 minutes. If that happens, run
`update admin_state set failures = 0, locked_until = null where id = 1;` in
the Railway database, then look at the failed `login` rows in `admin_log` to
see what is going on.

**Sign everyone out**: change only `ADMIN_SESSION_KEY` (run the script and
copy just that line, or any new long random string). Every existing admin
session ends; the password and codes stay the same.

The admin tests need `pip install pytest` and run as part of
`dev/test-local.sh`.

### Overview

`GET /admin-api/overview` (admin only) reads the advisor's tables over the
owner connection: DeepSeek balance, chats, shop taps. Until the advisor's
`2026-12-13_admin_overview.sql` has run, its `advisor` and `clicks` panels are
`null`; `moderation` still answers.

### Notices for the owner's assistant (OpenBot)

`GET /bot-api/notices` with `Authorization: Bearer KEY` says what needs the owner
now: reported and hidden posts, new shop applications, what partner shops ask for
(a password link, a new address or number, going on) or send to be checked, SSM
certificates that wait or run out, and trouble with Tanya. It only reads, and the key opens nothing else. It never sends a person's name, a
phone number or the text of a post.

- The owner makes the key in the admin (Numbers, "OpenBot"). It is shown once; the
  database keeps only its SHA-256. A new key replaces the old one.
- `bot_key.py` holds the key, `bot_notices.py` the notices. `bot/notices.py` runs at the
  owner's side every 15 minutes, decides what is new and prints the messages.
  `bot/README.md` has the text to give to OpenBot.
- Run `2026-12-28_bot_key.sql` first; until then these routes answer 503.
- Design: `docs/superpowers/specs/2026-12-25-openbot-notices-design.md`.

### Laptop aid (Bantuan Laptop)

Aid for students that gives a laptop, a voucher or money for one. OpenBot finds it on
official pages, the owner approves it in the admin, and students read it at `/api/aid`.

- Nothing the bot sends reaches students before the owner approves the version they looked
  at. By itself it can only say how a daily check went: nothing changed, or the page is gone.
- Its key (`SISWASPECS_AID_KEY` at the bot's side) is another one than for the notices.
  Neither opens the other's routes, nor the admin's.
- Open, closed or soon comes from the dates and the day in Malaysia. This API never opens
  a link it was sent.
- `aid_rules.py` has the rules for every field, `laptop_aid.py` the list and the decisions,
  `aid_api.py` the routes. `bot/aid.py` runs at the bot's side; `bot/README.md` has the text
  to give to OpenBot.
- Run `2027-01-01_laptop_aid.sql` first.
- Design: the site repo, `docs/specs/laptop-aid.md`.

## Partner shops (Rakan)

A shop applies on the Jadi Rakan page, the owner approves it in the admin, and
its card shows once the owner publishes it. Design: the site repo,
`docs/superpowers/specs/2026-12-24-rakan-accounts-design.md`.

- `rakan_rules.py`: what is allowed, dates, distances, and `public_card()`, the
  only thing that decides what students receive.
- `rakan_applications.py`: applications. A repeated phone or SSM number is
  marked for the owner; the sender always gets the same answer.
- `rakan_partners.py`: `draft` is edited, `live` is public, and only publishing
  copies one to the other. At most 5 partners for each campus: shops within
  10 km of it, and shops without premises that named it.
- `admin_rakan.py`: the owner's routes.
- `rakan_login.py`: one-time link, password and session of a shop. `rakan_api.py`
  has its routes under `/rakan-api`, which the site forwards like `/admin-api`.
  No route takes a shop id: the shop is always the one that is logged in.
- `rakan_shop.py`: hours, phone and closing dates go live at once; name, prices,
  photos and the offer wait in `draft` until the owner publishes or rejects.
- `rakan_branches.py`: a shop's other places, up to 5. Each has its own area,
  address, position, hours, phone, WhatsApp, photos and closed days, in a `draft`
  and a `live` like the shop's card; the rest is the main branch's. Students see
  one only while its shop is live. A shop takes one of a campus's 5 places,
  however many of its branches are near. Photos wait in their own table; one that
  was never sent goes after a day. Taps count under the branch's own id, or under
  its listing. Design: the site repo, `docs/specs/shop-branches.md`.
- `rakan_certificates.py`: the SSM certificate. A shop uploads one picture, the
  owner verifies or rejects it, and the file is deleted; only the dates stay.
  A card that is not live needs a checked certificate to be published. A live
  card never goes off by itself. The owner alone gets a link to the file, for 10
  minutes. Files nobody checked go after 30 days. Design: the site repo,
  `docs/specs/ssm-certificate.md`.
- `rakan_notices.py`: the bell on the shop's page. A notice is saved together with
  the owner's action and says what happened; only the kind and the facts are kept,
  and the page writes the words. The owner can also write to one shop or to every
  live one. Kept for 90 days. Design: the site repo, `docs/specs/shop-bell.md`.
- `partner_badge.py`: the small page behind the badge code a shop puts on its
  own website. The site forwards `/lencana` to it. Its fonts come from the site,
  so it looks right only there.
- `rakan_requests.py`: what a shop asks the owner to do. A request alone changes
  nothing.
- A shop marks its position in the form and in an address request. It is only a
  suggestion: approving, or `position` in the answer to a request, decides it.
- A shop without premises (it comes to the student or meets on campus) has
  `reach` instead of an address and a position: its ways to serve and 1 to 5
  campuses. The owner decides the campuses. Its card has no position. The address
  on its SSM certificate is checked with the certificate and never written down.
- `campuses.json` is a copy of the site's `data/campuses.json`. Update both.
- Contact name and number, SSM number, address, notes and payment details are
  never in a public answer. The WhatsApp number on the card is a separate field
  the shop agrees to show.
- The first visit of each day starts a tidy-up: rejected applications go after
  90 days, those outside the area or on the waiting list after 12 months, and
  ended partners after 12 months.

## Photos on reviews

One optional photo per review, shown only after the owner approves it.
Setting it up: [`docs/review-photos-setup.md`](docs/review-photos-setup.md).

- `photo_image.py` redraws every upload as two WebP copies (1,600px and 800px),
  so location and other hidden data never reach the bucket.
- `photo_store.py` is the private bucket. Viewers are redirected to a link that
  lasts 10 minutes.
- `photos.py` holds the rules. A photo is public only while it and its review
  are both approved. Deleting hides it first, so a bucket failure can never
  leave a removed photo on show; it stays in the waiting list for another try.
- Uploads pause while 200 photos wait for approval.
- Uploads use two threads of their own and at most 8 at a time, so hostile or
  stuck ones cannot slow reviews down. A JPEG with over 100 scans is refused:
  a crafted one can take minutes to decode.

## Tests

Run the tests against a throwaway local Postgres, never the real database:

```bash
dev/test-local.sh
```

It needs the Postgres binaries (14 or later) and `requirements.txt`. It builds
a fresh database from `dev/schema.sql` (rebuilt from the code, since the
original production schema is not in this repo) plus every migration, runs
`test_api.py`, and deletes it all afterwards.

The advisor's tables live in the advisor repo's migrations, so
`dev/advisor-tables.sql` mirrors them for the tests (the Overview reads them).
It is loaded only by `dev/test-local.sh`.

`test_api.py` cleans up after itself. It proves the negative cases too — rate limit actually blocking, honeypot actually
dropping, CORS actually rejecting a foreign origin, `is_seed` not forgeable.
