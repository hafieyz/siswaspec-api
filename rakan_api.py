"""The shop's own routes, under /rakan-api on siswaspecs.com.

  * Netlify forwards /rakan-api like /admin-api, so the session cookie belongs
    to the site: __Host-, HttpOnly, Secure, SameSite=Strict. It is a different
    cookie from the owner's and opens nothing of the owner's.
  * Every POST needs `X-Rakan: 1` and an allowed Origin.
  * The shop is always the one the session belongs to. No route takes a shop id.
  * Link codes travel in the body, never in an address, so no log has them.
"""
import os
from datetime import date
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from limits import parse as parse_limit, parse_many
from psycopg.errors import UndefinedColumn, UndefinedTable
from pydantic import BaseModel, Field, TypeAdapter, ValidationError, model_validator

import photo_store
import rakan_branches as branches
import rakan_login as login
import rakan_notices as notices
import rakan_partners as partners
import rakan_requests as requests
import rakan_rules as rules
import rakan_shop as shop
from admin import allowed_origins, iso_dt
from request_ip import client_ip

COOKIE = '__Host-ss_rakan'
WRONG = 'wrong number or password'
_mobile = TypeAdapter(rules.Mobile)

# Per visitor, then for everyone together (see main.py for why both).
LIMITS = {
    'login': ('SISWASPEC_RAKAN_LOGIN_LIMIT', '10/minute', '60/minute'),
    'forgot': ('SISWASPEC_RAKAN_FORGOT_LIMIT', '3/minute;10/day', '20/minute'),
    'write': ('SISWASPEC_RAKAN_WRITE_LIMIT', '60/minute', '300/minute'),
    'photo': ('SISWASPEC_RAKAN_PHOTO_LIMIT', '10/minute;60/day', '30/minute'),
    'certificate': ('SISWASPEC_RAKAN_CERTIFICATE_LIMIT', '5/minute;20/day', '30/minute'),
}


def limited(name: str):
    env, each, everyone = LIMITS[name]

    def check(request: Request) -> None:
        hit = request.app.state.limiter.limiter.hit
        if not (all(hit(one, f'rakan-{name}', client_ip(request))
                    for one in parse_many(os.environ.get(env, each)))
                and hit(parse_limit(everyone), f'rakan-{name}-all')):
            raise HTTPException(status_code=429, detail='too many requests')
    return check


def from_site(request: Request) -> None:
    if (request.headers.get('x-rakan') != '1'
            or request.headers.get('origin') not in allowed_origins()):
        raise HTTPException(status_code=403, detail='forbidden')


def shop_errors():
    """Turn the shop's errors into answers its page can act on."""
    try:
        yield
    except login.Wrong:
        raise HTTPException(status_code=401, detail=WRONG)
    except login.Paused:
        raise HTTPException(status_code=429, detail='paused')
    except login.DeadLink:
        raise HTTPException(status_code=410, detail='link not valid')
    except shop.Ended:
        raise HTTPException(status_code=409, detail='ended')
    except partners.Stale:
        raise HTTPException(status_code=409, detail='stale')
    except shop.PricesWaiting:
        raise HTTPException(status_code=409, detail='prices waiting')
    except shop.NothingNew:
        raise HTTPException(status_code=409, detail='nothing new')
    except shop.NotLive:
        raise HTTPException(status_code=409, detail='not live')
    except partners.TooMany:
        raise HTTPException(status_code=409, detail='too many photos')
    except partners.UnknownPhoto:
        raise HTTPException(status_code=422, detail='unknown photo')
    except partners.WrongPlace:
        raise HTTPException(status_code=422, detail='wrong kind of place')
    except branches.Gone:
        raise HTTPException(status_code=404, detail='not found')
    except branches.TooMany:
        raise HTTPException(status_code=409, detail='too many branches')
    except branches.SameArea:
        raise HTTPException(status_code=409, detail='same area')
    except partners.NotReady as exc:
        raise HTTPException(status_code=422, detail={'missing': exc.missing})
    except partners.NotFound:
        raise HTTPException(status_code=401, detail='not signed in')
    except photo_store.StoreDown:
        raise HTTPException(status_code=503, detail='photos not available')
    except (UndefinedTable, UndefinedColumn):
        raise HTTPException(status_code=503, detail='Rakan login not available')


def signed_in(request: Request) -> dict:
    """The partner this session belongs to, or 401."""
    token = request.cookies.get(COOKIE)
    row = login.shop_for(token) if token else None
    if row is None:
        raise HTTPException(status_code=401, detail='not signed in')
    return row


OPEN = [Depends(from_site), Depends(shop_errors)]
WRITE = [Depends(from_site), Depends(limited('write')), Depends(shop_errors)]
PHOTO = [Depends(from_site), Depends(limited('photo')), Depends(shop_errors)]
CERTIFICATE = [Depends(from_site), Depends(limited('certificate')), Depends(shop_errors)]
Shop = Annotated[dict, Depends(signed_in)]
router = APIRouter(prefix='/rakan-api')


def set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=login.SESSION_DAYS * 86400, path='/', secure=True,
                        httponly=True, samesite='strict')


# ------------------------------------------------------------------ login ---
class LoginIn(BaseModel):
    phone: str = Field(max_length=30)
    password: str = Field(max_length=200)


class CodeIn(BaseModel):
    code: str = Field(max_length=100)


class PasswordIn(CodeIn):
    password: str = Field(min_length=10, max_length=200)


class ForgotIn(BaseModel):
    phone: rules.Mobile


@router.post('/login', dependencies=[OPEN[0], Depends(limited('login')), OPEN[1]])
def log_in(response: Response, body: LoginIn):
    try:
        phone = _mobile.validate_python(body.phone)
    except ValidationError:
        raise login.Wrong
    set_cookie(response, login.login(phone, body.password))
    return {'status': 'ok'}


@router.post('/link', dependencies=[OPEN[0], Depends(limited('login')), OPEN[1]])
def look_at_link(body: CodeIn):
    row = login.link_shop(body.code)
    return {'shopName': (row['live'] or row['draft'])['name'], 'phone': row['contact_phone'],
            'first': row['password_hash'] is None}


@router.post('/password', dependencies=[OPEN[0], Depends(limited('login')), OPEN[1]])
def set_password(response: Response, body: PasswordIn):
    set_cookie(response, login.set_password(body.code, body.password))
    return {'status': 'ok'}


@router.post('/forgot', status_code=202,
             dependencies=[OPEN[0], Depends(limited('forgot')), OPEN[1]])
def forgot(body: ForgotIn):
    requests.forgot(body.phone)
    return {'accepted': True}


@router.post('/logout', status_code=204, dependencies=WRITE)
def log_out(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token:
        login.logout(token)
    response.delete_cookie(COOKIE, path='/', secure=True, httponly=True, samesite='strict')


# --------------------------------------------------------------- own page ---
@router.get('/me', dependencies=[Depends(shop_errors)])
def me(row: Shop):
    out = shop.page(row)
    out['sentAt'] = iso_dt(out['sentAt']) if out['sentAt'] else None
    out['photoUrls'] = partners.photo_urls(row, out['branches'])
    for b in out['branches']:
        b['sentAt'] = iso_dt(b['sentAt']) if b['sentAt'] else None
    return out


# --------------------------------------------------------------- the bell ---
@router.get('/notices', dependencies=[Depends(shop_errors)])
def bell(row: Shop):
    return {'notices': [{**n, 'at': iso_dt(n['at'])} for n in notices.of(row['id'])]}


class SeenIn(BaseModel):
    ids: list[int] = Field(max_length=notices.MOST)


@router.post('/notices/seen', status_code=204, dependencies=WRITE)
def notices_seen(row: Shop, body: SeenIn):
    notices.seen(row['id'], body.ids)


# ------------------------------------------------------- what it may change ---
class HoursIn(BaseModel):
    hours: rules.Hours


class PhoneIn(BaseModel):
    phone: Optional[rules.Mobile]


class TodayIn(BaseModel):
    closed: bool


class ClosingIn(BaseModel):
    first: Optional[date]
    last: Optional[date]

    @model_validator(mode='after')
    def makes_sense(self):
        if (self.first is None) != (self.last is None):
            raise ValueError('give both days or neither')
        if self.first and not shop.closing_ok(self.first, self.last):
            raise ValueError('not possible closing dates')
        return self


class DraftIn(BaseModel):
    rev: int
    changes: rules.ShopPart
    send: bool


class RevIn(BaseModel):
    rev: int


class RequestIn(rules.Pin):
    kind: Literal['address', 'number', 'continue']
    address: Optional[rules.text(300)] = None
    phone: Optional[rules.Mobile] = None
    # Instead of an address, from a shop that has no premises (any more):
    reach: Optional[rules.ReachAsked] = None
    area: Optional[rules.text(80)] = None

    @model_validator(mode='after')
    def has_its_value(self):
        given = [k for k in ('address', 'phone', 'reach', 'area') if getattr(self, k) is not None]
        if given not in {'address': (['address'], ['reach', 'area']), 'number': (['phone'],),
                         'continue': ([],)}[self.kind]:
            raise ValueError('an address, a reach and its area, or a number, for its own kind only')
        if self.lat is not None and self.address is None:
            raise ValueError('a position only goes with an address')
        return self


@router.post('/hours', dependencies=WRITE)
def hours(row: Shop, body: HoursIn):
    shop.set_now(row['id'], hours=body.hours)
    return {'status': 'saved'}


@router.post('/phone', dependencies=WRITE)
def phone(row: Shop, body: PhoneIn):
    shop.set_now(row['id'], phone=body.phone)
    return {'status': 'saved'}


@router.post('/closed-today', dependencies=WRITE)
def closed_today(row: Shop, body: TodayIn):
    shop.close(row['id'], shop.shut_today if body.closed else shop.open_again)
    return {'status': 'saved'}


@router.post('/closing', dependencies=WRITE)
def closing(row: Shop, body: ClosingIn):
    shop.close(row['id'], shop.shut_between(body.first, body.last))
    return {'status': 'saved'}


@router.post('/prices-right', dependencies=WRITE)
def prices_right(row: Shop):
    shop.prices_still_right(row['id'])
    return {'status': 'saved'}


@router.post('/draft', dependencies=WRITE)
def draft(row: Shop, body: DraftIn):
    whole = body.changes.model_dump(mode='json')  # nested defaults included
    changes = {k: whole[k] for k in body.changes.model_fields_set}
    return {'rev': shop.save(row['id'], body.rev, changes, body.send)}


@router.post('/discard', dependencies=WRITE)
def discard(row: Shop, body: RevIn):
    return {'rev': shop.discard(row['id'], body.rev)}


@router.post('/requests', status_code=202, dependencies=WRITE)
def ask(row: Shop, body: RequestIn):
    if body.kind != 'continue' and not shop.can_edit(row):
        raise shop.Ended
    requests.add(row['id'], body.kind, body.address or body.area or body.phone, body.lat, body.lon,
                 body.reach and body.reach.model_dump())
    return {'accepted': True}


# ---------------------------------------------------------------- branches ---
class BranchIn(BaseModel):
    branch: rules.Branch


class NewBranchIn(BranchIn):
    same: Literal[True]  # the same business, with the same SSM number


class SaveBranchIn(BranchIn):
    rev: int


@router.post('/branches', status_code=201, dependencies=WRITE)
def add_branch(row: Shop, body: NewBranchIn):
    return {'id': branches.add(row['id'], body.branch.model_dump())}


@router.post('/branches/{bid}', dependencies=WRITE)
def save_branch(row: Shop, bid: str, body: SaveBranchIn):
    branches.save(row['id'], bid, body.rev, body.branch.model_dump())
    return {'status': 'saved'}


@router.post('/branches/{bid}/discard', dependencies=WRITE)
def discard_branch_change(row: Shop, bid: str, body: RevIn):
    branches.discard(row['id'], bid, body.rev)
    return {'status': 'saved'}


@router.post('/branches/{bid}/closed-today', dependencies=WRITE)
def branch_closed_today(row: Shop, bid: str, body: TodayIn):
    branches.close(row['id'], bid, shop.shut_today if body.closed else shop.open_again)
    return {'status': 'saved'}


@router.post('/branches/{bid}/closing', dependencies=WRITE)
def branch_closing(row: Shop, bid: str, body: ClosingIn):
    branches.close(row['id'], bid, shop.shut_between(body.first, body.last))
    return {'status': 'saved'}


@router.post('/branches/{bid}/remove', dependencies=WRITE)
def remove_branch(row: Shop, bid: str):
    branches.remove(row['id'], bid)
    return {'status': 'removed'}
