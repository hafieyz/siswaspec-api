"""The owner's Rakan routes under /admin-api: applications and partners.

Uses admin.py's session, write header and log. The photo upload is in main.py,
beside the other upload, because it shares its reader and its threads.
"""
from datetime import date, timedelta
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.errors import UndefinedColumn, UndefinedTable
from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, model_validator

import admin_store
import photo_store
import rakan_applications as applications
import rakan_branches as branches
import rakan_certificates as certificates
import rakan_login as login
import rakan_notices as notices
import rakan_partners as partners
import rakan_requests as requests
import rakan_rules as rules
import rakan_shop as shop
from admin import ip_hash, iso_dt, require_admin, require_configured, require_write

LONGEST_TERM = timedelta(days=750)  # a slip of the finger, not a real date
LONGEST_CERTIFICATE = timedelta(days=3660)  # the same; a registration runs 1 to 5 years


def rakan_errors():
    """Turn the Rakan errors into answers the admin page can act on."""
    try:
        yield
    except partners.NotFound:
        raise HTTPException(status_code=404, detail='not found')
    except partners.Stale:
        raise HTTPException(status_code=409, detail='stale')
    except partners.Full:
        raise HTTPException(status_code=409, detail='full')
    except partners.Taken:
        raise HTTPException(status_code=409, detail='listing taken')
    except login.NumberInUse:
        raise HTTPException(status_code=409, detail='number in use')
    except requests.NotAnAddress:
        raise HTTPException(status_code=422, detail='not an address request')
    except requests.AlreadyOpen:
        raise HTTPException(status_code=409, detail='already open')
    except partners.WrongPlace:
        raise HTTPException(status_code=422, detail='wrong kind of place')
    except branches.Gone:
        raise HTTPException(status_code=404, detail='not found')
    except branches.TooMany:
        raise HTTPException(status_code=409, detail='too many branches')
    except branches.SameArea:
        raise HTTPException(status_code=409, detail='same area')
    except branches.HasBranches:
        raise HTTPException(status_code=409, detail='has branches')
    except (shop.NotLive, shop.Ended):
        raise HTTPException(status_code=409, detail='not live')
    except partners.DatePassed:
        raise HTTPException(status_code=409, detail='end date passed')
    except partners.NotEnded:
        raise HTTPException(status_code=409, detail='end it first')
    except partners.TooMany:
        raise HTTPException(status_code=409, detail='too many photos')
    except partners.UnknownPhoto:
        raise HTTPException(status_code=422, detail='unknown photo')
    except partners.NotReady as exc:
        raise HTTPException(status_code=422, detail={'missing': exc.missing})
    except certificates.Replaced:
        raise HTTPException(status_code=409, detail='replaced')
    except certificates.NotExpired:
        raise HTTPException(status_code=409, detail='not expired')
    except certificates.AddressToCheck:
        raise HTTPException(status_code=422, detail='address not checked')
    except notices.Ended:
        raise HTTPException(status_code=409, detail='ended')
    except notices.NoLiveShops:
        raise HTTPException(status_code=409, detail='no live shops')
    except photo_store.StoreDown:
        raise HTTPException(status_code=503, detail='photos not available')
    except (UndefinedTable, UndefinedColumn):
        raise HTTPException(status_code=503, detail='Rakan not available')


# In this order, so nobody without a session learns anything else.
READ = [Depends(require_configured), Depends(require_admin), Depends(rakan_errors)]
WRITE = [Depends(require_configured), Depends(require_admin), Depends(require_write),
         Depends(rakan_errors)]
router = APIRouter(prefix='/admin-api')


def note(request: Request, action: str, kind: str, item: str, detail: str = '') -> None:
    admin_store.log(action, True, kind, item[:64], detail=detail, ip_hash=ip_hash(request))


# ------------------------------------------------------------- applications ---
class StatusIn(BaseModel):
    status: Literal['new', 'info', 'waitlist', 'rejected']
    reason: Optional[Literal['area', 'ssm', 'address', 'details', 'branch']] = None

    @model_validator(mode='after')
    def reason_only_when_rejected(self):
        if (self.status == 'rejected') != (self.reason is not None):
            raise ValueError('a rejection needs a reason, nothing else has one')
        return self


class Place(rules.Pin):
    """Where the owner puts a shop: a position, or campuses when it has no premises."""
    campuses: Optional[rules.Campuses] = None

    @model_validator(mode='after')
    def one_kind_of_place(self):
        if (self.lat is None) == (self.campuses is None):
            raise ValueError('a position or campuses')
        return self


class ApproveIn(Place):
    ssmChecked: Literal[True]
    addressChecked: bool = False  # without premises, later: with the certificate
    shopId: Optional[str] = Field(None, pattern=rules.SHOP_ID)

    @model_validator(mode='after')
    def fits_the_kind_of_shop(self):
        if self.campuses and self.shopId:
            raise ValueError('a shop without premises has no listing')
        if not self.campuses and not self.addressChecked:
            raise ValueError('the address is checked first')
        return self


def application_out(a: dict) -> dict:
    return {'id': a['id'], 'shopName': a['shop_name'], 'address': a['address'], 'area': a['area'],
            'lat': a.get('lat'), 'lon': a.get('lon'),  # the shop's own pin
            'reach': a.get('reach'),  # instead of an address
            'contactName': a['contact_name'], 'contactPhone': a['contact_phone'], 'ssm': a['ssm'],
            'services': a['services'], 'status': a['status'], 'reason': a['reason'],
            'repeat': a['repeat'], 'branchOf': a['branch_of'], 'createdAt': iso_dt(a['created_at'])}


@router.get('/applications', dependencies=READ)
def list_applications():
    rows = applications.for_owner()
    return {'waiting': [application_out(a) for a in rows if a['status'] != 'rejected'],
            'rejected': [application_out(a) for a in rows if a['status'] == 'rejected']}


@router.post('/applications/{app_id}/status', dependencies=WRITE)
def application_status(request: Request, app_id: str, body: StatusIn):
    if not applications.set_status(app_id, body.status, body.reason):
        raise partners.NotFound
    note(request, 'application-status', 'application', app_id,
         f'{body.status} {body.reason or ""}'.strip())
    return {'status': body.status}


@router.post('/applications/{app_id}/approve', status_code=201, dependencies=WRITE)
def approve_application(request: Request, app_id: str, body: ApproveIn):
    pid = partners.approve(app_id, body.shopId, body.lat, body.lon, body.campuses,
                           body.addressChecked)
    note(request, 'application-approve', 'partner', pid)
    return {'id': pid}


@router.post('/applications/{app_id}/delete', dependencies=WRITE)
def delete_application(request: Request, app_id: str):
    if not applications.delete(app_id):
        raise partners.NotFound
    note(request, 'application-delete', 'application', app_id)
    return {'status': 'deleted'}


# ----------------------------------------------------------------- partners ---
Day = Annotated[date, AfterValidator(rules.not_future)]


class DetailsIn(rules.Pin):
    """An address and a position, or a reach for a shop without premises."""
    contactName: rules.text(80)
    contactPhone: rules.Mobile
    ssm: rules.Ssm
    address: Optional[rules.text(300)] = None
    reach: Optional[rules.Reach] = None
    shopId: Optional[str] = Field(None, pattern=rules.SHOP_ID)
    notes: Annotated[str, BeforeValidator(rules.tidy), Field(max_length=500)] = ''

    @model_validator(mode='after')
    def one_kind_of_place(self):
        premises = [self.address is not None, self.lat is not None]
        if any(premises) if self.reach else not all(premises):
            raise ValueError('an address and a position, or a reach')
        if self.reach and self.shopId:
            raise ValueError('a shop without premises has no listing')
        return self

    def columns(self) -> dict:
        return {'contact_name': self.contactName, 'contact_phone': self.contactPhone,
                'ssm': self.ssm, 'address': self.address, 'lat': self.lat, 'lon': self.lon,
                'reach': self.reach and self.reach.model_dump(), 'shop_id': self.shopId,
                'notes': self.notes}


def not_expired(d: date) -> date:
    if not rules.today() < d <= rules.today() + LONGEST_CERTIFICATE:
        raise ValueError('is not a date a certificate runs until')
    return d


class SeenIn(BaseModel):
    """What the owner read on a certificate. expiresOn is always said: null is a
    Sdn. Bhd. or PLT, whose certificate has no such date."""
    matches: Literal[True]
    expiresOn: Optional[Annotated[date, AfterValidator(not_expired)]]
    addressChecked: bool = False


class CreateIn(DetailsIn):
    ssmChecked: Literal[True]
    addressChecked: bool = False
    agreedOn: Day
    certificate: Optional[SeenIn] = None  # none: the shop uploads it

    @model_validator(mode='after')
    def address_checked_in_time(self):
        if not self.addressChecked and (self.address or self.certificate):
            raise ValueError('the address is checked with the shop or its certificate')
        return self


class DraftIn(BaseModel):
    rev: int
    content: rules.Content


class PublishIn(BaseModel):
    rev: int


class TermIn(BaseModel):
    plan: Literal['trial', 'paid']
    amountRm: Optional[int] = Field(None, ge=1, le=9999)
    paidOn: Optional[Day] = None
    endsOn: date

    @model_validator(mode='after')
    def fits_the_plan(self):
        paid = self.plan == 'paid'
        if paid != (self.amountRm is not None) or paid != (self.paidOn is not None):
            raise ValueError('a paid plan has an amount and a date, a free one has neither')
        if self.endsOn > rules.today() + LONGEST_TERM:
            raise ValueError('is too far away')
        return self


def certificate_out(r: dict, waiting: dict | None) -> dict | None:
    day = rules.today()
    out = certificates.look(r, waiting, day)
    return out and {
        **out, 'askedOn': r['cert_asked_on'], 'waitUntil': r['cert_wait_until'],
        'late': certificates.late(r, waiting, day), 'file': waiting and waiting['id'],
        'sentAt': iso_dt(waiting['created_at']) if waiting else None}


def partner_out(r: dict, places: list[dict], taps: dict, waiting: dict | None) -> dict:
    return {
        'id': r['id'], 'shopId': r['shop_id'], 'state': partners.state(r), 'rev': r['rev'],
        'contactName': r['contact_name'], 'contactPhone': r['contact_phone'], 'ssm': r['ssm'],
        'address': r['address'], 'lat': r['lat'], 'lon': r['lon'], 'reach': r.get('reach'),
        'notes': r['notes'],
        'agreedOn': r['agreed_on'], 'ssmCheckedOn': r['ssm_checked_on'],
        'addressCheckedOn': r['address_checked_on'],
        'plan': r['plan'], 'amountRm': r['amount_rm'], 'paidOn': r['paid_on'],
        'startsOn': r['starts_on'], 'endsOn': r['ends_on'], 'endedOn': r['ended_on'],
        'draft': r['draft'], 'live': r['live'], 'changed': r['draft'] != r['live'],
        'missing': partners.missing_for(r), 'certificate': certificate_out(r, waiting),
        'photoUrls': partners.photo_urls(r, places), 'taps': taps['taps'], 'mainTaps': taps['mainTaps'],
        'branches': [{**b, 'sentAt': iso_dt(b['sentAt']) if b['sentAt'] else None, 'shopId': row['shop_id']}
                     for b, row in zip(taps['branches'], places)],
        # Part B. .get(): the columns may not exist until its migration has run.
        'hasPassword': bool(r.get('password_hash')), 'rejectReason': r.get('reject_reason'),
        'sentAt': iso_dt(r['sent_at']) if r.get('sent_at') else None,
        'closedUntil': rules.closed_until(r, rules.today()),
    }


@router.get('/partners', dependencies=READ)
def list_partners():
    return [partner_out(*found) for found in partners.for_owner()]


@router.post('/partners', status_code=201, dependencies=WRITE)
def create_partner(request: Request, body: CreateIn):
    seen = body.certificate and {'expires_on': body.certificate.expiresOn}
    pid = partners.create(body.columns(), body.agreedOn, body.addressChecked, seen)
    note(request, 'partner-create', 'partner', pid)
    return {'id': pid}


@router.post('/partners/{pid}/details', dependencies=WRITE)
def partner_details(request: Request, pid: str, body: DetailsIn):
    partners.save_details(pid, body.columns())
    note(request, 'partner-details', 'partner', pid)
    return {'status': 'saved'}


@router.post('/partners/{pid}/draft', dependencies=WRITE)
def partner_draft(request: Request, pid: str, body: DraftIn):
    rev = partners.save_draft(pid, body.rev, body.content)
    note(request, 'partner-draft', 'partner', pid)
    return {'rev': rev}


@router.post('/partners/{pid}/publish', dependencies=WRITE)
def publish_partner(request: Request, pid: str, body: PublishIn):
    partners.publish(pid, body.rev)
    note(request, 'partner-publish', 'partner', pid)
    return {'status': 'published'}


@router.post('/partners/{pid}/hide', dependencies=WRITE)
def hide_partner(request: Request, pid: str):
    partners.hide(pid)
    note(request, 'partner-hide', 'partner', pid)
    return {'status': 'draft'}


@router.post('/partners/{pid}/end', dependencies=WRITE)
def end_partner(request: Request, pid: str):
    partners.end(pid)
    note(request, 'partner-end', 'partner', pid)
    return {'status': 'ended'}


@router.post('/partners/{pid}/term', dependencies=WRITE)
def partner_term(request: Request, pid: str, body: TermIn):
    partners.set_term(pid, body.plan, body.amountRm, body.paidOn, body.endsOn)
    note(request, 'partner-term', 'partner', pid, f'{body.plan} until {body.endsOn}')
    return {'status': 'saved'}


@router.post('/partners/{pid}/delete', dependencies=WRITE)
def delete_partner(request: Request, pid: str):
    partners.delete(pid)
    note(request, 'partner-delete', 'partner', pid)
    return {'status': 'deleted'}


# ----------------------------------------------------------------- branches ---
Listed = Annotated[str, Field(pattern=rules.SHOP_ID)]


class BranchIn(BaseModel):
    branch: rules.Branch
    shopId: Optional[Listed]  # always said, like expiresOn above


class SaveBranchIn(BranchIn):
    rev: int


class ApproveBranchIn(rules.Pin):
    """A position only where the owner moved the pin."""
    rev: int
    checked: Literal[True]
    shopId: Optional[Listed]


class RejectBranchIn(BaseModel):
    rev: int
    reason: rules.text(300)


@router.post('/partners/{pid}/branches', status_code=201, dependencies=WRITE)
def add_branch(request: Request, pid: str, body: BranchIn):
    bid = branches.add_by_owner(pid, body.branch.model_dump(), body.shopId)
    note(request, 'branch-add', 'partner', pid, bid)
    return {'id': bid}


@router.post('/partners/{pid}/branches/{bid}/save', dependencies=WRITE)
def save_branch(request: Request, pid: str, bid: str, body: SaveBranchIn):
    branches.save_by_owner(pid, bid, body.rev, body.branch.model_dump(), body.shopId)
    note(request, 'branch-save', 'partner', pid, bid)
    return {'status': 'saved'}


@router.post('/partners/{pid}/branches/{bid}/approve', dependencies=WRITE)
def approve_branch(request: Request, pid: str, bid: str, body: ApproveBranchIn):
    branches.approve(pid, bid, body.rev, body.lat, body.lon, body.shopId)
    note(request, 'branch-approve', 'partner', pid, bid)
    return {'status': 'live'}


@router.post('/partners/{pid}/branches/{bid}/reject', dependencies=WRITE)
def reject_branch(request: Request, pid: str, bid: str, body: RejectBranchIn):
    branches.reject(pid, bid, body.rev, body.reason)
    note(request, 'branch-reject', 'partner', pid, bid)
    return {'status': 'rejected'}


@router.post('/partners/{pid}/branches/{bid}/remove', dependencies=WRITE)
def remove_branch(request: Request, pid: str, bid: str):
    branches.remove(pid, bid, by_owner=True)
    note(request, 'branch-remove', 'partner', pid, bid)
    return {'status': 'removed'}


# -------------------------------------------------------- SSM certificate ---
class VerifyIn(SeenIn):
    file: str  # the one the owner looked at


class RefuseIn(BaseModel):
    file: str
    reason: Literal['blurry', 'expired', 'mismatch', 'ic', 'other']


def until(expires_on: date | None) -> str:
    return f'until {expires_on}' if expires_on else 'no expiry date'


@router.get('/partners/{pid}/certificate', dependencies=READ)
def certificate_link(pid: str):
    return certificates.link(pid)


@router.post('/partners/{pid}/certificate/verify', dependencies=WRITE)
def verify_certificate(request: Request, pid: str, body: VerifyIn):
    certificates.verify(pid, body.file, body.expiresOn, body.addressChecked)
    note(request, 'certificate-verify', 'partner', pid, until(body.expiresOn))
    return {'status': 'verified'}


@router.post('/partners/{pid}/certificate/reject', dependencies=WRITE)
def reject_certificate(request: Request, pid: str, body: RefuseIn):
    certificates.reject(pid, body.file, body.reason)
    note(request, 'certificate-reject', 'partner', pid, body.reason)
    return {'status': 'rejected'}


@router.post('/partners/{pid}/certificate/seen', dependencies=WRITE)
def certificate_seen(request: Request, pid: str, body: SeenIn):
    certificates.seen(pid, body.expiresOn, body.addressChecked)
    note(request, 'certificate-seen', 'partner', pid, until(body.expiresOn))
    return {'status': 'verified'}


@router.post('/partners/{pid}/certificate/ask', dependencies=WRITE)
def ask_for_certificate(request: Request, pid: str):
    certificates.ask(pid)
    note(request, 'certificate-ask', 'partner', pid)
    return {'status': 'asked'}


@router.post('/partners/{pid}/certificate/wait', dependencies=WRITE)
def wait_for_certificate(request: Request, pid: str):
    day = certificates.wait(pid)
    note(request, 'certificate-wait', 'partner', pid, f'until {day}')
    return {'until': day}


# ---------------------------------------------------- the shop's own login ---
class RejectIn(BaseModel):
    rev: int
    reason: Optional[rules.text(300)]  # the shop sees it; none puts the changes back


class PositionIn(Place):
    place: rules.text(80)  # the area students see


class DecideIn(BaseModel):
    status: Literal['open', 'done', 'dismissed']
    position: Optional[PositionIn] = None  # moves the shop to the address it asked for
    logout: bool = False  # its phone was lost or stolen: end every login as well

    @model_validator(mode='after')
    def only_when_done(self):
        if (self.position or self.logout) and self.status != 'done':
            raise ValueError('only a request that is done changes a shop')
        return self


@router.post('/partners/{pid}/link', status_code=201, dependencies=WRITE)
def partner_link(request: Request, pid: str):
    """The code is shown once, here. It is not logged and can't be read again."""
    code, until = login.make_link(pid)
    note(request, 'partner-link', 'partner', pid)
    return {'code': code, 'expiresAt': iso_dt(until)}


@router.post('/partners/{pid}/logout', dependencies=WRITE)
def partner_logout(request: Request, pid: str):
    login.logout_everywhere(pid)
    note(request, 'partner-logout', 'partner', pid)
    return {'status': 'logged out'}


@router.post('/partners/{pid}/reject', dependencies=WRITE)
def reject_changes(request: Request, pid: str, body: RejectIn):
    partners.reject(pid, body.rev, body.reason)
    note(request, 'partner-reject', 'partner', pid, '' if body.reason else 'undone')
    return {'status': 'rejected' if body.reason else 'waiting'}


@router.get('/requests', dependencies=READ)
def list_requests():
    return [{'id': r['id'], 'kind': r['kind'], 'value': r['value'], 'partnerId': r['partner_id'],
             'shopName': r['shop_name'], 'contactPhone': r['contact_phone'],
             'address': r['address'], 'place': r['place'],
             'lat': r.get('lat'), 'lon': r.get('lon'), 'nowLat': r['now_lat'], 'nowLon': r['now_lon'],
             'reach': r.get('reach'), 'nowReach': r['now_reach'],
             'endsOn': r['ends_on'], 'createdAt': iso_dt(r['created_at'])}
            for r in requests.for_owner()]


@router.post('/requests/{rid}', dependencies=WRITE)
def decide_request(request: Request, rid: str, body: DecideIn):
    pid = requests.decide(rid, body.status, body.position and body.position.model_dump(), body.logout)
    note(request, 'partner-request', 'partner', pid, body.status)
    if body.logout:
        note(request, 'partner-logout', 'partner', pid)
    return {'status': body.status}


# ------------------------------------------------------- messages to shops ---
class Words(rules.Strict):
    title: rules.text(60)
    text: rules.long_text(300)


class MessageIn(rules.Strict):
    id: str = Field(pattern='^[0-9a-f]{32}$')
    to: Optional[str] = Field(None, max_length=64)  # none: every live shop
    ms: Words
    en: Optional[Words] = None
    # The part of the shop's page its button opens.
    go: Optional[Literal['closing', 'hours', 'photos', 'services', 'offer', 'certificate']] = None


def message_out(m: dict) -> dict:
    return {**m, 'at': iso_dt(m['at']), 'readAt': iso_dt(m['readAt']) if m['readAt'] else None}


def note_message(request: Request, action: str, mid: str, to: str | None, detail: str = '') -> None:
    """Who it went to, never the text."""
    note(request, action, *(('partner', to) if to else ('message', mid)), detail)


@router.get('/messages', dependencies=READ)
def list_messages():
    return [message_out(m) for m in notices.sent()]


@router.post('/messages', status_code=201, dependencies=WRITE)
def send_message(request: Request, body: MessageIn):
    m = notices.send(body.id, body.to, body.ms.model_dump(), body.en and body.en.model_dump(), body.go)
    n = m['sentTo']
    note_message(request, 'message-send', body.id, body.to,
                 '' if body.to else f"to {n} {'shop' if n == 1 else 'shops'}")
    return message_out(m)


@router.post('/messages/{mid}/delete', dependencies=WRITE)
def delete_message(request: Request, mid: str):
    note_message(request, 'message-delete', mid, notices.delete(mid))
    return {'deleted': True}
