"""The partner badge a shop puts on its own website, as one small page.

The site forwards /lencana here, so this page can be shown inside other websites
while every other page of siswaspecs.com refuses to be (the site repo,
docs/specs/partner-badge.md). It runs no script and sets no cookie. When there
is no live shop, or anything goes wrong, it is empty: an error message must
never appear on a shop's website.
"""
import base64
import hashlib
from html import escape

from fastapi.responses import HTMLResponse

import rakan_partners

KEEP = 300  # seconds a badge may be kept, so how long an ended shop can show

WORDS = {
    'ms': {'badge': 'Kedai rakan', 'offer': 'Tawaran pelajar', 'open': 'Lihat kami di SiswaSpecs',
           'href': 'https://siswaspecs.com/#/explore/shops/'},
    'en': {'badge': 'Partner shop', 'offer': 'Student offer', 'open': 'See us on SiswaSpecs',
           'href': 'https://siswaspecs.com/en/#/explore/shops/'},
}

# The site's assets/brand/logo-mark-rakan.svg.
LOGO = (
    '<svg viewBox="280 222 470 390" aria-hidden="true"><g fill="none" stroke="#7a4a12" '
    'stroke-width="16" stroke-linecap="round" stroke-linejoin="round"><path d="M349 '
    '346V522q0 8 8 8H669q8 0 8-8V446"/><path d="M296 556H452q6 0 9 6l4 7q3 6 9 6H551q6 0 '
    '9-6l4-7q3-6 9-6H729q4 0 3 5q-8 33-40 33H333q-32 0-40-33q-1-5 3-5Z"/></g><g '
    'fill="#33261a"><path d="M304 293 506 233q5-2 10 0L719 294q6 6 0 12L516 371q-5 2-10 '
    '0L304 306q-7-6 0-13Z"/><path d="M401 352 511 389 623 352V397q0 16-15 22L520 455q-9 '
    '4-18 0L416 419q-15-6-15-22Z"/><path d="M686 304H698V378q14 20 14 34a20 20 0 0 1-40 '
    '0q0-14 14-34Z"/></g></svg>')

# The page stays see-through, and "light" for the browser even with the dark
# card: a frame whose scheme differs from its page gets a solid background.
STYLE = """
@font-face{font-family:Bricolage;src:url(/vendor/fonts/bricolage-grotesque-latin-opsz-normal.woff2) format("woff2");font-weight:200 800;font-display:swap}
@font-face{font-family:Geist;src:url(/vendor/fonts/geist-latin-wght-normal.woff2) format("woff2");font-weight:100 900;font-display:swap}
:root{color-scheme:light;--card:oklch(99.5% .005 78);--rule:oklch(89% .014 78);--ink:oklch(24.5% .02 68);--ink2:oklch(43% .018 70);--deep:oklch(52% .13 52)}
.gelap{--card:oklch(23.5% .011 78);--rule:oklch(35% .012 78);--ink:oklch(95% .008 78);--ink2:oklch(80% .012 78);--deep:oklch(80% .12 76)}
*{box-sizing:border-box;margin:0}
body{font:15px/1.4 Geist,system-ui,sans-serif;background:transparent}
a{display:block;color:var(--ink);text-decoration:none;border-radius:12px}
a:focus-visible{outline:3px solid oklch(56% .17 250);outline-offset:-3px}
.card{max-width:300px;padding:14px;border:1px solid var(--rule);background:var(--card)}
.small{width:max-content;border-radius:10px}
.gold{position:relative;isolation:isolate;overflow:hidden;display:flex;align-items:center;gap:10px;min-height:52px;padding:6px 16px 6px 10px;border-radius:10px;color:oklch(27% .04 68);background:linear-gradient(135deg,oklch(93% .07 88),oklch(84% .12 82) 55%,oklch(91% .08 88));box-shadow:inset 0 0 0 1px oklch(62% .11 75),inset 0 0 0 3px oklch(95% .05 88)}
.gold svg{flex:none;width:34px}
.gold small{display:block;font-size:13px;line-height:1.2}
.gold b{display:block;font:700 18px/1.2 Bricolage,system-ui,sans-serif}
.offer{margin-top:10px;font-weight:600;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;overflow-wrap:anywhere}
.label{margin-top:10px;font-size:13px;color:var(--ink2)}
.label+.offer{margin-top:0}
.open{margin-top:10px;font-weight:600;color:var(--deep);text-decoration:underline;text-underline-offset:3px}
@media(prefers-reduced-motion:no-preference){
.gold::before{content:"";position:absolute;z-index:-1;inset:-40% -60%;background:linear-gradient(105deg,transparent 40%,oklch(99% .03 90/.95) 50%,transparent 60%);transform:translateX(55%);animation:shine 1.6s .4s cubic-bezier(.22,1,.36,1) backwards}
a:hover .gold::before{animation:again 1.2s cubic-bezier(.22,1,.36,1)}
@keyframes shine{from{transform:translateX(-55%)}to{transform:translateX(55%)}}
@keyframes again{from{transform:translateX(-55%)}to{transform:translateX(55%)}}}
"""

# No frame-ancestors: any page may show the badge. "*" would block a file on a
# computer and the sandboxed previews of website builders.
HEADERS = {
    'Content-Security-Policy': (
        "default-src 'none'; style-src 'sha256-%s'; font-src 'self'; form-action 'none'; "
        "base-uri 'none'"
        % base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode()),
    'Cross-Origin-Resource-Policy': 'cross-origin',
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    'X-Robots-Tag': 'noindex',
}


def _page(body: str, lang: str, dark: bool, status: int) -> HTMLResponse:
    dark_class = ' class="gelap"' if dark else ''
    return HTMLResponse(
        f'<!DOCTYPE html><html lang="{lang}"{dark_class}>'
        '<head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f'<title>SiswaSpecs</title><style>{STYLE}</style></head><body>{body}</body></html>',
        status_code=status,
        headers={**HEADERS, 'Cache-Control': f'public, max-age={KEEP}' if status == 200 else 'no-store'})


def nothing(status: int = 200) -> HTMLResponse:
    return _page('', 'ms', False, status)


def show(pid: str, size: str, lang: str, colour: str) -> HTMLResponse:
    card = rakan_partners.live_card(pid)
    if card is None:
        return nothing()
    lang = lang if lang in WORDS else 'ms'
    small = size == 'kecil'
    w = WORDS[lang]
    inside = (f'<span class="gold">{LOGO}<span><small>{w["badge"]}</small>'
              '<b>SiswaSpecs</b></span></span>')
    if not small:
        offer = card['offer'] and (card['offer'].get(lang) or card['offer']['ms'])
        if offer:
            inside += f'<p class="label">{w["offer"]}</p><p class="offer">{escape(offer)}</p>'
        inside += f'<p class="open">{w["open"]}</p>'
    return _page(f'<a class="{"small" if small else "card"}" href="{w["href"]}{escape(card["id"])}" '
                 f'target="_blank" rel="noopener">{inside}</a>', lang, colour == 'gelap', 200)
