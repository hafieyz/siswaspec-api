"""Laptop aid: the routes for students, for OpenBot and for the owner.

  * /api/aid is public, without a credential: read, a tap, and "Maklumat salah?".
  * /bot-api/aid needs the bot's second key, which opens nothing else and can only
    read our list, send a proposal and say how a daily check went.
  * /admin-api/aid needs the owner's session, and for a write the header and the
    Origin, as every admin route.
"""
import logging
import os
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from limits import parse as parse_limit, parse_many
from psycopg import OperationalError
from psycopg.errors import UndefinedTable
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ValidationError

import admin_store
import aid_rules as rules
import laptop_aid as aids
from admin import ip_hash, iso_dt, require_admin, require_configured, require_write
from request_ip import client_ip

log = logging.getLogger('siswaspec')

# Per visitor, then for everyone together (see main.py for why both, and why a read
# has no second one).
LIMITS = {
    'read': ('SISWASPEC_READ_LIMIT', '120/minute', None),
    'tap': ('SISWASPEC_TAP_LIMIT', '30/minute', '300/minute'),
    'report': ('SISWASPEC_AID_REPORT_LIMIT', '10/minute', '60/minute'),
    'bot': ('SISWASPEC_AID_BOT_LIMIT', '60/minute', None),
}


def limited(name: str):
    env, each, everyone = LIMITS[name]

    def check(request: Request) -> None:
        hit = request.app.state.limiter.limiter.hit
        if not (all(hit(one, f'aid-{name}', client_ip(request))
                    for one in parse_many(os.environ.get(env, each)))
                and (everyone is None or hit(parse_limit(everyone), f'aid-{name}-all'))):
            raise HTTPException(status_code=429, detail='too many requests')
    return check


def aid_errors():
    """Turn the errors into answers the page, the bot and the admin can act on."""
    try:
        yield
    except aids.Gone:
        raise HTTPException(status_code=404, detail='not found')
    except aids.Stale:
        raise HTTPException(status_code=409, detail='stale')
    except aids.AddressToCheck:
        raise HTTPException(status_code=422, detail='address not checked')
    except aids.Refused as exc:
        raise HTTPException(status_code=429 if exc.why.startswith('too many') else 409,
                            detail={'why': exc.why, **exc.more})
    except ValidationError as exc:  # a change that does not go with the details we have
        raise HTTPException(status_code=422, detail={'why': 'does not fit', 'errors': [
            e['msg'] for e in exc.errors(include_url=False, include_input=False, include_context=False)]})
    except UndefinedTable:
        log.error('laptop aid: table missing; run migrations/2027-01-01_laptop_aid.sql')
        raise HTTPException(status_code=503, detail='laptop aid not available yet')
    except (PoolTimeout, OperationalError):
        log.exception('laptop aid: database unavailable')
        raise HTTPException(status_code=503, detail='database unavailable')


def require_bot(request: Request) -> None:
    if not aids.KEY.use(request.headers.get('authorization')):
        raise HTTPException(status_code=401, detail='wrong key')


BOT = [Depends(limited('bot')), Depends(aid_errors), Depends(require_bot)]
# In this order, so nobody without a session learns anything else.
READ = [Depends(require_configured), Depends(require_admin), Depends(aid_errors)]
WRITE = [Depends(require_configured), Depends(require_admin), Depends(require_write), Depends(aid_errors)]
AidId = Annotated[str, Path(pattern=r'^aid-[0-9a-f]{12}$')]
ProposalId = Annotated[str, Path(pattern=r'^ap-[0-9a-f]{12}$')]
router = APIRouter()


# ---------------------------------------------------------------- students ---
@router.get('/api/aid', dependencies=[Depends(limited('read')), Depends(aid_errors)])
def get_aid():
    return aids.public()


@router.post('/api/aid/{aid_id}/tap/{kind}', status_code=204,
             dependencies=[Depends(limited('tap')), Depends(aid_errors)])
def tap_aid(request: Request, aid_id: AidId, kind: Literal['page', 'whatsapp']):
    # 204 also when it was not counted: the page ignores the reply.
    aids.tap(aid_id, kind, client_ip(request))


@router.post('/api/aid/{aid_id}/report', status_code=204,
             dependencies=[Depends(limited('report')), Depends(aid_errors)])
def report_aid(request: Request, aid_id: AidId):
    aids.report(aid_id, ip_hash(request))


# ----------------------------------------------------------------- OpenBot ---
class CheckIn(BaseModel):
    result: Literal['same', 'gone']


@router.get('/bot-api/aid', dependencies=BOT)
def bot_list():
    return aids.for_bot()


@router.post('/bot-api/aid/proposals', status_code=201, dependencies=BOT)
def bot_propose(response: Response, payload: rules.ProposalIn):
    """201 for one more that waits; 200 when it took the place of one, or was there."""
    pid, new = aids.propose(payload)
    if not new:
        response.status_code = 200
    return {'id': pid}


@router.post('/bot-api/aid/{aid_id}/check', dependencies=BOT)
def bot_check(aid_id: AidId, payload: CheckIn):
    aids.check(aid_id, payload.result == 'gone')
    return {'saved': True}


# --------------------------------------------------------------- the owner ---
class SaveIn(BaseModel):
    rev: int
    aid: rules.AidIn


class DecideIn(BaseModel):
    rev: int


class ApproveIn(DecideIn):
    checked: bool = False  # the owner opened the address
    aid: Optional[rules.AidIn] = None  # "Edit first"


def _note(request: Request, action: str, item: str | None = None) -> None:
    admin_store.log(action, True, 'aid' if item else None, item, ip_hash=ip_hash(request))


def _iso(row: dict, *names: str) -> dict:
    return {**row, **{n: iso_dt(row[n]) if row[n] else None for n in names}}


@router.get('/admin-api/aid', dependencies=READ)
def admin_list():
    out, key = aids.for_owner(), aids.KEY.state()
    return {'aids': [_iso(a, 'linkBadAt', 'reportedAt') for a in out['aids']],
            'waiting': [_iso(p, 'sentAt') for p in out['waiting']],
            'lastSeen': iso_dt(key['last_used_at']) if key and key['last_used_at'] else None}


@router.post('/admin-api/aid', status_code=201, dependencies=WRITE)
def admin_add(request: Request, payload: rules.AidIn):
    aid_id = aids.add(payload)
    _note(request, 'aid-add', aid_id)
    return {'id': aid_id}


@router.post('/admin-api/aid/{aid_id}', dependencies=WRITE)
def admin_save(request: Request, aid_id: AidId, payload: SaveIn):
    aids.save(aid_id, payload.rev, payload.aid)
    _note(request, 'aid-save', aid_id)
    return {'id': aid_id}


@router.post('/admin-api/aid/{aid_id}/{what}', dependencies=WRITE)
def admin_mark(request: Request, aid_id: AidId, what: Literal['hide', 'show', 'right', 'opens']):
    """right: a student's report was wrong. opens: the owner opened the official page."""
    if what in ('hide', 'show'):
        aids.hide(aid_id, what == 'hide')
    elif what == 'right':
        aids.is_right(aid_id)
    else:
        aids.check(aid_id, gone=False)
    _note(request, f'aid-{what}', aid_id)
    return {'id': aid_id}


@router.post('/admin-api/aid/proposals/{proposal_id}/approve', dependencies=WRITE)
def admin_approve(request: Request, proposal_id: ProposalId, payload: ApproveIn):
    aid_id = aids.approve(proposal_id, payload.rev, payload.checked, payload.aid)
    _note(request, 'aid-approve', aid_id)
    return {'id': aid_id}


@router.post('/admin-api/aid/proposals/{proposal_id}/reject', dependencies=WRITE)
def admin_reject(request: Request, proposal_id: ProposalId, payload: DecideIn):
    aids.reject(proposal_id, payload.rev)
    _note(request, 'aid-reject', proposal_id)
    return {'id': proposal_id}


@router.get('/admin-api/aid-key', dependencies=READ)
def admin_key():
    row = aids.KEY.state()
    return {'exists': row is not None, 'createdAt': iso_dt(row['created_at']) if row else None,
            'lastUsedAt': iso_dt(row['last_used_at']) if row and row['last_used_at'] else None}


@router.post('/admin-api/aid-key', status_code=201, dependencies=WRITE)
def admin_new_key(request: Request):
    key = aids.KEY.create()
    _note(request, 'aid-key-create')
    return {'key': key}


@router.post('/admin-api/aid-key/revoke', dependencies=WRITE)
def admin_revoke_key(request: Request):
    if not aids.KEY.revoke():
        raise HTTPException(status_code=404, detail='No key')
    _note(request, 'aid-key-revoke')
    return {'revoked': True}
