"""Rakan (partner shops): the rules that need no database.

Design: site repo, docs/superpowers/specs/2026-12-24-rakan-accounts-design.md
and 2026-12-24-rakan-shops-design.md. Text is stored as typed, tidied; the
page shows it as text, never as HTML.
"""
import calendar
import json
import math
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal, Optional

from pydantic import (AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field,
                      model_serializer, model_validator)

MYT = timezone(timedelta(hours=8))  # Malaysia has no daylight saving
NEAR_KM = 10
MOST_PER_CAMPUS = 5
MOST_CAMPUSES = 5        # one shop without premises can name
FREE_MONTHS = 3
EXTRA_DAYS = 7           # a card stays this long after its end date
PRICES_CHECK_MONTHS = 3  # the owner is reminded
PRICES_HIDE_MONTHS = 4   # students see "Tanya kedai"

SERVICES = ('windows', 'ssd', 'ram', 'battery', 'screen', 'keyboard', 'cleaning', 'data',
            'used-check', 'software')
ServiceKey = Literal[SERVICES]
PhotoLabel = Literal['front', 'counter', 'service', 'laptops', 'parts', 'other']
SHOP_ID = r'^[a-z0-9][a-z0-9-]{1,59}$'
# As in the site's shop-info.js.
STATES = ('Johor', 'Kedah', 'Kelantan', 'Kuala Lumpur', 'Labuan', 'Melaka', 'Negeri Sembilan', 'Pahang',
          'Perak', 'Perlis', 'Pulau Pinang', 'Putrajaya', 'Sabah', 'Sarawak', 'Selangor', 'Terengganu')

# A copy of the site's data/campuses.json. Update both together.
CAMPUSES = json.loads((Path(__file__).parent / 'campuses.json').read_text())['campuses']
CampusId = Literal[tuple(c['id'] for c in CAMPUSES)]


# -------------------------------------------------------------------- text ---
def line(v: str) -> str:
    """One tidy line: no control, direction or invisible characters."""
    kept = ''.join(' ' if ch.isspace() else ch for ch in v
                   if ch.isspace() or not unicodedata.category(ch).startswith('C'))
    return ' '.join(kept.split())


def lines(v: str) -> str:
    """The same, line by line, with at most one empty line in between."""
    kept = '\n'.join(line(x) for x in re.split(r'\r\n|\r|\n', v))
    return re.sub(r'\n{3,}', '\n\n', kept).strip()


def mobile(v: str) -> str:
    """A Malaysian number as digits from 60, whichever way it was typed."""
    digits = re.sub(r'[\s()+.-]', '', v)
    if digits.startswith('0'):
        digits = '6' + digits
    if not re.fullmatch(r'60(1\d{8,9}|[3-9]\d{7,8})', digits, re.ASCII):
        raise ValueError('not a Malaysian phone number')
    return digits


def ssm_key(v: str) -> str:
    """For comparing registration numbers: letters and digits only."""
    return re.sub(r'[^A-Z0-9]', '', v.upper())


def _ssm(v: str) -> str:
    if len(re.findall(r'[0-9]', v)) < 5:
        raise ValueError('not a registration number')
    return v


_RULE = re.compile(r'(?:Mo|Tu|We|Th|Fr|Sa|Su|PH)(?:[-,](?:Mo|Tu|We|Th|Fr|Sa|Su|PH))* '
                   r'(?:off|([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d))', re.ASCII)


def _hours(v: str) -> str:
    """The same form the site's shop-info.js reads: "Mo-Sa 10:00-19:00; Su off"."""
    opens = False
    for piece in v.split('; '):
        m = _RULE.fullmatch(piece)
        if not m:
            raise ValueError('not readable opening hours')
        if m[1]:
            opens = True
            if (m[3], m[4]) <= (m[1], m[2]):
                raise ValueError('closes before it opens')
    if not opens:
        raise ValueError('never open')
    return v


def tidy(v):
    return line(v) if isinstance(v, str) else v


def text(most: int):
    return Annotated[str, BeforeValidator(tidy), Field(min_length=1, max_length=most)]


def long_text(most: int):
    return Annotated[str, BeforeValidator(lambda v: lines(v) if isinstance(v, str) else v),
                     Field(min_length=1, max_length=most)]


Mobile = Annotated[str, Field(max_length=30), AfterValidator(mobile)]
Ssm = Annotated[str, BeforeValidator(tidy), Field(max_length=40), AfterValidator(_ssm)]
Lat = Annotated[float, Field(ge=0.8, le=7.5)]     # Malaysia
Lon = Annotated[float, Field(ge=99.5, le=119.5)]


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


# ------------------------------------------------------------------- input ---
class Pin(BaseModel):
    """Where a shop says it is on the map. None: the map did not load, or an
    older page sent this. The owner always decides the position that counts."""
    lat: Optional[Lat] = None
    lon: Optional[Lon] = None

    @model_validator(mode='after')
    def both_or_neither(self):
        if (self.lat is None) != (self.lon is None):
            raise ValueError('a position has two numbers')
        return self


def once_each(v: list) -> list:
    if len(set(v)) != len(v):
        raise ValueError('something is listed twice')
    return v


Campuses = Annotated[list[CampusId], Field(min_length=1, max_length=MOST_CAMPUSES),
                     AfterValidator(once_each)]


class Reach(Strict):
    """A shop without premises: how it serves students, and at which campuses."""
    ways: Annotated[list[Literal['visit', 'campus', 'post']], Field(max_length=3),
                    AfterValidator(once_each)]
    campuses: Campuses

    @model_validator(mode='after')
    def meets_the_student(self):
        if not {'visit', 'campus'} & set(self.ways):
            raise ValueError('by post alone is not enough')
        return self


class ReachAsked(Reach):
    """The same in a form. other: a campus that is not on our list, as typed."""
    campuses: Annotated[list[CampusId], Field(max_length=MOST_CAMPUSES), AfterValidator(once_each)]
    other: Optional[text(80)] = None

    @model_validator(mode='after')
    def somewhere(self):
        if not self.campuses and self.other is None:
            raise ValueError('no campus')
        return self


class ApplicationIn(Pin):
    """A shop with premises gives its address, one without gives its reach."""
    website: str = Field('', max_length=200)  # honeypot: people never see it

    shopName: text(80)
    address: Optional[text(300)] = None
    reach: Optional[ReachAsked] = None
    area: text(80)
    contactName: text(80)
    whatsapp: Mobile
    ssm: Ssm
    services: Annotated[list[ServiceKey], Field(min_length=1, max_length=len(SERVICES)),
                        AfterValidator(once_each)]
    agreeRules: Literal[True]
    agreeStore: Literal[True]

    @model_validator(mode='after')
    def one_kind_of_place(self):
        if (self.address is None) == (self.reach is None):
            raise ValueError('an address or a reach')
        if self.reach and self.lat is not None:
            raise ValueError('a position only goes with an address')
        return self


class Service(Strict):
    key: ServiceKey
    priceRm: Optional[int] = Field(None, ge=1, le=9999)  # None: "Ikut sebut harga"


class Offer(Strict):
    ms: text(80)
    en: Optional[text(80)] = None
    code: str = Field(pattern=r'^[A-Z0-9]{3,12}$')


class Photo(Strict):
    id: str = Field(pattern=r'^[0-9a-f]{32}$')
    label: PhotoLabel


# The form the site's shop-links.js keeps a link in. Update both together.
_WEBSITE = re.compile(r"https://((?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+)(?:/[\w.~!$&'()*+,;=:@%/-]*(?<!/))?",
                      re.ASCII)
_NOT_A_WEBSITE = re.compile(r'(?:^|\.)(?:(?:(?:facebook|fb|instagram|tiktok)\.com|threads\.(?:com|net))$|'
                            r'(?:shopee|lazada|shp)\.)')
_FACEBOOK = re.compile(r'[\w%][\w.%-]*|profile\.php\?id=\d+|(?:share|p)/[\w.%-]{2,}|'
                       r'(?:people|pages)/[\w.%-]+/\d+', re.ASCII)
_ACCOUNT = re.compile(r'[\w.]{1,50}', re.ASCII)


def _website(v: str) -> str:
    m = _WEBSITE.fullmatch(v)
    if not m or _NOT_A_WEBSITE.search(m[1]):
        raise ValueError('not the address of a website')
    return v


def _kept(pattern: re.Pattern):
    def check(v: str) -> str:
        if not pattern.fullmatch(v):
            raise ValueError('not an account')
        return v
    return Annotated[str, Field(max_length=208), AfterValidator(check)]


class Links(Strict):
    """A shop's own website and accounts. Only the filled ones are kept."""
    website: Optional[Annotated[str, Field(max_length=208), AfterValidator(_website)]] = None
    facebook: Optional[_kept(_FACEBOOK)] = None
    instagram: Optional[_kept(_ACCOUNT)] = None
    threads: Optional[_kept(_ACCOUNT)] = None
    tiktok: Optional[_kept(_ACCOUNT)] = None

    @model_serializer
    def filled(self) -> dict[str, str]:
        return {k: v for k, v in self if v is not None}


def stored(card: dict) -> dict:
    """A card as we keep it. One without links has no "links", like every card
    from before them, so that comparing the two finds no change."""
    return {k: v for k, v in card.items() if k != 'links' or v}


def not_future(v: date) -> date:
    if v > today():
        raise ValueError('is in the future')
    return v


Hours = Annotated[str, Field(max_length=200), AfterValidator(_hours)]


class ShopPart(Strict):
    """The part of the card a shop writes itself and the owner checks."""
    name: Optional[text(80)] = None
    services: list[Service] = Field([], max_length=len(SERVICES))
    offer: Optional[Offer] = None
    photos: list[Photo] = Field([], max_length=5)  # the first is the cover
    links: Links = Links()

    @model_validator(mode='after')
    def no_repeats(self):
        once_each([s.key for s in self.services])
        once_each([p.id for p in self.photos])
        return self


class Content(ShopPart):
    """Everything on a partner's card. A draft may be unfinished."""
    place: Optional[text(80)] = None
    hours: Optional[Hours] = None
    phone: Optional[Mobile] = None
    whatsapp: Optional[Mobile] = None
    pricesOn: Optional[Annotated[date, AfterValidator(not_future)]] = None


class Branch(Strict):
    """One more place of a shop. The rest of its card is the main branch's."""
    place: text(80)
    address: text(300)
    lat: Lat
    lon: Lon
    hours: Hours
    phone: Optional[Mobile] = None
    whatsapp: Optional[Mobile] = None  # None: the main branch's
    photos: list[Photo] = Field([], max_length=3)  # the first shows the shop front

    @model_validator(mode='after')
    def no_repeats(self):
        once_each([p.id for p in self.photos])
        return self


def missing(c: Content) -> list[str]:
    """What a card still needs before it can be published. The offer, phone and
    photos are optional, and so are the links: the card simply leaves them out."""
    out = [k for k in ('name', 'place', 'hours', 'whatsapp', 'services') if not getattr(c, k)]
    if c.pricesOn is None and any(s.priceRm is not None for s in c.services):
        out.append('pricesOn')
    return out


# --------------------------------------------------------- dates and places ---
def now() -> datetime:
    return datetime.now(MYT)


def today() -> date:
    return now().date()


def add_months(d: date, n: int) -> date:
    years, month = divmod(d.month - 1 + n, 12)
    year, month = d.year + years, month + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a, b = math.radians(lat1), math.radians(lat2)
    h = (math.sin((b - a) / 2) ** 2
         + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 12742 * math.asin(math.sqrt(h))


def area(place: str) -> str:
    """"Kajang, Selangor" without its state, as the site shows it."""
    parts = [p.strip() for p in place.split(',') if p.strip()]
    if len(parts) > 1 and parts[-1].casefold() in [s.casefold() for s in STATES]:
        parts.pop()
    return ', '.join(parts)


def campuses_near(lat: float, lon: float) -> list[dict]:
    return [c for c in CAMPUSES if km(lat, lon, c['lat'], c['lon']) <= NEAR_KM]


def campuses_of(row: dict) -> list[str]:
    """Where a partner takes one of the places: the campuses it named, or the
    ones near its premises. .get(): see closed_until."""
    if row.get('reach'):
        return row['reach']['campuses']
    return [c['id'] for c in campuses_near(row['lat'], row['lon'])]


# ------------------------------------------------------------- what is live ---
def is_live(row: dict, day: date) -> bool:
    return (row['status'] == 'published' and row['live'] is not None
            and row['ends_on'] is not None
            and day <= row['ends_on'] + timedelta(days=EXTRA_DAYS))


def closed_until(row: dict, day: date) -> date | None:
    """The last day of a closing that covers today. Nothing has to clear it:
    the next day it simply no longer counts. .get(): the columns may not exist
    until the part B migration has run."""
    first, last = row.get('closed_from'), row.get('closed_to')
    if first and first <= day <= last:
        return last
    return day if row.get('closed_day') == day else None


def public_card(row: dict, day: date) -> dict:
    """What students get: named fields only, so a new private column can never
    slip out."""
    live = row['live']
    on = date.fromisoformat(live['pricesOn']) if live['pricesOn'] else None
    old = on is not None and day > add_months(on, PRICES_HIDE_MONTHS)
    return {
        'id': row['id'], 'shopId': row['shop_id'], 'lat': row['lat'], 'lon': row['lon'],
        'reach': row.get('reach'),  # only for a shop without premises
        **{k: live[k] for k in ('name', 'place', 'hours', 'phone', 'whatsapp', 'offer', 'photos')},
        'links': live.get('links'),
        'services': [{'key': s['key'], 'priceRm': None if old else s['priceRm']}
                     for s in live['services']],
        'pricesOn': None if old else live['pricesOn'],
        'askPrice': old,
        'closedUntil': closed_until(row, day),
    }
