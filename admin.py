"""Admin routes under /admin-api: login, logout, session, and the guards.

Security posture:
  * Every route answers 503 until all four ADMIN_* variables are set. The env
    is read on each request, so rotating ADMIN_SESSION_KEY signs everyone out
    without a restart.
  * Login checks the password AND the code before deciding, and claims a TOTP
    step or recovery code only when the password is right, so a wrong-password
    attempt cannot burn the owner's valid code. Every failure gets the same
    401 body; 5 failures lock login for everyone for 15 minutes.
  * The session is an HMAC-signed expiry in a __Host- cookie (HttpOnly, Secure,
    SameSite=Strict). Writes also need `X-Admin: 1` and an allowed Origin.
"""
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from limits import parse as parse_limit
from pydantic import BaseModel, Field

import admin_store
from admin_auth import make_session, matching_step, recovery_hash, session_expiry, verify_password
from request_ip import client_ip

now: Callable[[], float] = time.time  # tests monkeypatch this

# Serialises check-lock -> verify -> record in login, so parallel attempts
# cannot all pass the lock check before any failure is counted (5 is exact).
# Assumes ONE process: the Procfile runs a single uvicorn worker. With several
# workers each would have its own lock and this guarantee would not hold.
_login_lock = threading.Lock()

ENV_NAMES = ('ADMIN_PASSWORD_HASH', 'ADMIN_TOTP_SECRET', 'ADMIN_RECOVERY_HASHES',
             'ADMIN_SESSION_KEY')
COOKIE = '__Host-ss_admin'
SESSION_TTL = 8 * 3600
WRONG = 'Wrong password or code'
RECOVERY_FORMAT = re.compile(r'[A-Za-z0-9]{4}-[A-Za-z0-9]{4}')

# Same salt rule as main.reporter_hash; without SISWASPEC_IP_SALT the log's
# ip_hash only matches within one process.
IP_SALT = os.environ.get('SISWASPEC_IP_SALT') or secrets.token_hex(16)


def configured() -> bool:
    return all(os.environ.get(name) for name in ENV_NAMES)


def require_configured() -> None:
    if not configured():
        raise HTTPException(status_code=503, detail='Admin not configured')


router = APIRouter(prefix='/admin-api', dependencies=[Depends(require_configured)])


def allowed_origins() -> list[str]:
    # Parsed exactly as main.ALLOWED_ORIGINS is.
    return [
        o.strip() for o in os.environ.get(
            'SISWASPEC_ALLOWED_ORIGINS',
            'https://siswaspecs.com,https://www.siswaspecs.com,https://siswaspec.netlify.app',
        ).split(',') if o.strip()
    ]


def ip_hash(request: Request) -> str:
    return hashlib.sha256(f'{IP_SALT}:{client_ip(request)}'.encode()).hexdigest()[:32]


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def require_admin(request: Request) -> int:
    """The session's expiry (unix seconds), or 401."""
    value = request.cookies.get(COOKIE)
    expiry = session_expiry(os.environ['ADMIN_SESSION_KEY'], value, now()) if value else None
    if expiry is None:
        raise HTTPException(status_code=401, detail='Not signed in')
    return expiry


def require_write(request: Request) -> None:
    if (request.headers.get('x-admin') != '1'
            or request.headers.get('origin') not in allowed_origins()):
        raise HTTPException(status_code=403, detail='Forbidden')


def login_rate_limit(request: Request) -> None:
    # Uses the app's own slowapi Limiter storage. Not the decorator: that would
    # need main's Limiter object here, and admin.py cannot import main.
    limit = parse_limit(os.environ.get('SISWASPEC_ADMIN_LOGIN_LIMIT', '10/minute'))
    if not request.app.state.limiter.limiter.hit(limit, 'admin-login', client_ip(request)):
        raise HTTPException(status_code=429, detail='Too many requests')


def set_session_cookie(response: Response, value: str, max_age: int) -> None:
    response.set_cookie(COOKIE, value, max_age=max_age, path='/', secure=True,
                        httponly=True, samesite='strict')


def _code_matches(code: str, t: float) -> tuple[str, object] | None:
    """('step', n) or ('recovery', hash) when the code is valid; nothing is claimed."""
    step = matching_step(os.environ['ADMIN_TOTP_SECRET'], code, t)
    if step is not None:
        return ('step', step)
    if RECOVERY_FORMAT.fullmatch(code):
        h = recovery_hash(code)
        known = [x.strip().lower() for x in os.environ['ADMIN_RECOVERY_HASHES'].split(',')]
        if any(hmac.compare_digest(h, k) for k in known if k):
            return ('recovery', h)
    return None


class LoginIn(BaseModel):
    password: str = Field(max_length=200)
    code: str = Field(max_length=20)


@router.post('/login', status_code=204,
             dependencies=[Depends(require_write), Depends(login_rate_limit)])
def login(request: Request, payload: LoginIn):
    # Sync route (runs in the threadpool), so a blocking lock is fine here.
    with _login_lock:
        t = now()
        until = admin_store.locked_until(t)
        if until is not None:
            return JSONResponse(status_code=429,
                                content={'detail': 'Locked', 'until': iso(until)})

        password_ok = verify_password(payload.password, os.environ['ADMIN_PASSWORD_HASH'])
        match = _code_matches(payload.code.strip(), t)
        if not password_ok:
            detail = 'wrong password'
        elif match is None:
            detail = 'wrong code'
        elif match[0] == 'step' and not admin_store.claim_step(match[1]):
            detail = 'code already used'
        elif match[0] == 'recovery' and not admin_store.claim_recovery(match[1]):
            detail = 'recovery code already used'
        else:
            detail = ''

        if detail:
            admin_store.record_failure(t)
            admin_store.log('login', False, detail=detail, ip_hash=ip_hash(request))
            raise HTTPException(status_code=401, detail=WRONG)

        admin_store.record_success()
        admin_store.log('login', True, detail=match[0], ip_hash=ip_hash(request))
        response = Response(status_code=204)
        value = make_session(os.environ['ADMIN_SESSION_KEY'], t, SESSION_TTL)
        set_session_cookie(response, value, SESSION_TTL)
        return response


@router.post('/logout', status_code=204, dependencies=[Depends(require_write)])
def logout(request: Request):
    # Clearing the cookie needs no session; only a real sign-out is logged.
    try:
        require_admin(request)
        admin_store.log('logout', True, ip_hash=ip_hash(request))
    except HTTPException:
        pass
    response = Response(status_code=204)
    set_session_cookie(response, '', 0)
    return response


@router.get('/session')
def session(expiry: int = Depends(require_admin)):
    return {'expiresAt': iso(expiry)}
