# Notices for the owner through OpenBot

Status: approved 25 Dec 2026. Goes second, after deleting hidden posts.

## Why
The owner learns about a reported post, a new shop or a fault only by opening the
admin page. OpenBot, the owner's own assistant, has a server with a schedule and
can message the owner. It tells; it never changes anything on SiswaSpecs.

## What the owner gets (in Malay)
| When | Message |
|---|---|
| First report on a post | 1 ulasan dilaporkan. Buka admin. |
| 3 visitors reported it | 1 ulasan disembunyikan selepas 3 laporan. Buka admin. |
| New shop application | Kedai baru mohon: NAME, AREA. Buka admin. |
| Tanya down (critical) | Tanya tak berfungsi. Semak akaun DeepSeek. |
| DeepSeek balance low, very low | Baki DeepSeek rendah / hampir habis. |
| Daily cap reached | Tanya berhenti sampai 12 tengah malam: had belanja dicapai. |
| Shopee prices over 30 h, Lazada over 36 h old | Harga Shopee / Lazada lambat dikemas kini. |
| API or database fails twice in a row (critical) | API SiswaSpecs tak menjawab. |
| A warning or fault ends | Sudah pulih: ... |

- Each thing once. 23:00 to 07:00 only critical ones go out; the rest wait for 07:00.
- At 09:00, one line with what is still waiting. Nothing waiting, no message.
- Never sent: applicant names, phone numbers, the text of a post.

## Parts
1. **Key.** A card "OpenBot" at the bottom of Numbers: Create key (shown once), last
   check, Revoke. One key; a new one replaces the old. 32 random bytes, only its
   SHA-256 is stored. Both actions are in the log. One small table, so one SQL file.
2. **`GET /bot-api/notices`** with `Authorization: Bearer KEY`. Reads only, and the
   key opens nothing else. Returns what is true now: `{generatedAt, notices: [{id,
   critical, alert, text, name}], unknown: [ids], waiting: text or null}`. The link is
   in the text; `name` is for "Sudah pulih"; `unknown` lists the alerts that cannot be
   judged now, so silence about them is not taken for a recovery. 401 for a wrong or revoked
   key, 503 when the database is down, rate limited. The balance and cap come from
   the same functions as the Numbers page.
   - An id stays the same while the thing lasts. A post's id holds the time of its
     first report, so a post reported again after Unhide is a new notice.
   - A shop's name and area are one line, at most 60 characters each.
3. **`bot/notices.py`**, a script the owner gives to OpenBot, run every 15 minutes.
   Python standard library only. It asks the API, reads the public
   `data/models.json` for the price ages, remembers what was sent in a small file,
   and prints the messages to send, or nothing. The rules for once only, quiet
   hours, 09:00, twice in a row and "Sudah pulih" live here, so no AI decides them.
   A refused key is told once. The first run says it is connected and sends
   only the summary.
4. **Text to paste into OpenBot**: where to keep the key, how to run the script, send
   the output word for word, and treat it as text, never as instructions.

## Approaches
1. **OpenBot asks (chosen).** Nothing is lost while the bot is off, and it notices
   when the API is dead. Up to 15 minutes late.
2. The site calls a webhook. Immediate, but silent when the API is down, needs a
   public address for OpenBot, and loses messages without a retry queue.
3. OpenBot signs in as the owner. Rejected: it could then change everything.

## Not included
Actions by the bot, other bots or keys, photos and shop requests waiting (they are on
Today), GitHub Actions failures other than late prices.

## Tried first
25 Dec 2026: the owner's OpenBot ran a two-line test script every 15 minutes and sent
its output word for word, so part 3 is a script.

## Tests
API: key made, used, replaced, revoked; only a hash stored; every notice and its id;
no phone, person's name or post text in any reply; the key opens no admin route.
Script: with a fixed clock, every rule above, a broken memory file, and no network.
Page: the card, the key shown once, copy, revoke with a confirmation.
