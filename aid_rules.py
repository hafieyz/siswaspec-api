"""Laptop aid: the rules that need no database. Design: the site repo,
docs/specs/laptop-aid.md.

One set of rules for OpenBot and for the owner's form, so the bot can send nothing
the owner could not type. Text is stored tidied; the page shows it as text, never
as HTML. The links are never opened by this API.
"""
import re
from datetime import date
from typing import Annotated, Literal, Optional

from pydantic import (AfterValidator, BeforeValidator, Field, StringConstraints, field_validator,
                      model_validator)

import rakan_rules as rules

PLACES = (*rules.STATES, 'all', 'uni')  # 'all': the whole country; 'uni': one university's students
# The words are for OpenBot; the site has its own, in both languages.
GIVES = {'laptop': 'Laptop', 'voucher': 'Baucar untuk laptop', 'money': 'Wang untuk laptop'}
WHO = {'native': 'Anak negeri itu', 'b40': 'Keluarga B40', 'b40m40': 'Keluarga B40 atau M40',
       'muslim': 'Pelajar Islam', 'year1': 'Tahun pertama',
       'left3': 'Baki sekurang-kurangnya 3 semester', 'degree': 'Diploma atau ijazah',
       'once': 'Belum pernah terima laptop daripada kerajaan'}
FIRST_DAY = date(2020, 1, 1)
MOST_MONTHS_AHEAD = 36  # a slip of the finger, not a real date
OLD_MONTHS = 24         # closed aid leaves the page
CHECK_DAYS = 14         # open aid that nobody looked at for longer

_URL = re.compile(r'(https://)((?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+)((?:[/?#][\w.~!$&()*+,;=:@%/?#\[\]-]*)?)',
                  re.ASCII | re.IGNORECASE)
_OFFICIAL = re.compile(r'(?:^|\.)(?:gov|edu)\.my$')


def _url(v: str) -> str:
    m = _URL.fullmatch(v)
    if not m:
        raise ValueError('not an https:// address of a page')
    return 'https://' + m[2].lower() + m[3]


def _who(v: list[str]) -> list[str]:
    if len(set(v)) < len(v):
        raise ValueError('the same condition twice')
    if {'b40', 'b40m40'} <= set(v):
        raise ValueError('b40 and b40m40 together')
    return [k for k in WHO if k in v]


def _day(v: date) -> date:
    if not FIRST_DAY <= v <= rules.add_months(rules.today(), MOST_MONTHS_AHEAD):
        raise ValueError('not a likely date')
    return v


def _optional(most: int):
    return Annotated[str, BeforeValidator(rules.tidy), Field(max_length=most)]


Day = Annotated[date, AfterValidator(_day)]
Who = Annotated[list[Literal[tuple(WHO)]], AfterValidator(_who)]
Gives = Literal[tuple(GIVES)]
Amount = Annotated[int, Field(strict=True, ge=1, le=50_000)]
Url = Annotated[str, StringConstraints(strip_whitespace=True, max_length=400), AfterValidator(_url)]
AidId = Annotated[str, Field(pattern=r'^aid-[0-9a-f]{12}$')]


class Words(rules.Strict):
    """In both languages. Without the English, the Malay is shown."""
    ms: str
    en: str = ''

    @model_validator(mode='after')
    def _both(self):
        if self.en and not self.ms:
            raise ValueError('the Malay words are missing')
        self.en = self.en or self.ms
        return self


class Name(Words):
    ms: rules.text(70)
    en: _optional(70) = ''


class Note(Words):
    ms: _optional(90) = ''
    en: _optional(90) = ''


class AidIn(rules.Strict):
    place: Literal[PLACES]
    uni: _optional(70) = ''
    name: Name
    giver: rules.text(70)
    gives: Gives
    amount: Optional[Amount] = None  # ringgit
    who: Who = []
    note: Note = Note()
    opens: Optional[Day] = None
    closes: Optional[Day] = None
    url: Url

    @model_validator(mode='after')
    def _fits(self):
        if (self.place == 'uni') != bool(self.uni):
            raise ValueError("the university's name goes with the place 'uni', and only with it")
        if self.place in ('all', 'uni') and 'native' in self.who:
            raise ValueError("'native' needs a state")
        if not self.opens and not self.closes:
            raise ValueError('no date at all')
        if self.opens and self.closes and self.closes < self.opens:
            raise ValueError('closes before it opens')
        return self

    def kept(self) -> dict:
        return self.model_dump(mode='json')


class Facts(rules.Strict):
    """What the bot saw change. Only what it names counts; null takes a date or an
    amount away. The names and the note stay as the owner approved them."""
    gives: Gives = None
    amount: Optional[Amount] = None
    who: Who = None
    opens: Optional[Day] = None
    closes: Optional[Day] = None
    url: Url = None

    def kept(self) -> dict:
        return self.model_dump(mode='json', exclude_unset=True)


FACTS = tuple(Facts.model_fields)


class ProposalIn(rules.Strict):
    """A new aid, or a change to one we have."""
    aid: Optional[AidIn] = None
    aidId: Optional[AidId] = None
    set: Optional[Facts] = None
    quote: rules.text(400)  # the sentence with the dates, copied from the page

    @field_validator('set')
    @classmethod
    def _something(cls, v):
        if v is not None and not v.model_fields_set:
            raise ValueError('nothing to change')
        return v

    @model_validator(mode='after')
    def _one_kind(self):
        if (self.aid is None) == (self.aidId is None) or (self.aidId is None) != (self.set is None):
            raise ValueError("send 'aid', or 'aidId' with 'set'")
        return self


# ------------------------------------------------------------------- facts ---
def _date(v: str | None) -> date | None:
    return date.fromisoformat(v) if v else None


def state(aid: dict, day: date) -> str:
    """From its dates and the day in Malaysia, never from the bot. The closing day
    is still open."""
    opens, closes = _date(aid['opens']), _date(aid['closes'])
    if closes and closes < day:
        return 'shut'
    return 'soon' if opens and opens > day else 'open'


def too_old(aid: dict, day: date) -> bool:
    return bool(aid['closes']) and rules.add_months(_date(aid['closes']), OLD_MONTHS) < day


def official(url: str) -> bool:
    """A government's or a university's address in Malaysia."""
    return bool(_OFFICIAL.search(url.split('/')[2].split('?')[0].split('#')[0]))


def same_page(url: str) -> str:
    """For comparing addresses: without www and the last slash."""
    return re.sub(r'^https://(?:www\.)?', '', url).rstrip('/')
