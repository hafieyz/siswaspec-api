"""Admin auth primitives: scrypt password, RFC 6238 TOTP, recovery hash, signed session.

Pure standard library; no database access.
"""
import base64
import binascii
import hashlib
import hmac
import os
import struct

_N, _R, _P, _DKLEN = 16384, 8, 1, 32
_MAXMEM = 64 * 2**20


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=_DKLEN, maxmem=_MAXMEM
    )


def hash_password(password: str, salt: bytes | None = None) -> str:
    if salt is None:
        salt = os.urandom(16)
    digest = _scrypt(password, salt, _N, _R, _P)
    return "$".join(
        [
            "scrypt",
            str(_N),
            str(_R),
            str(_P),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        ]
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(hash_b64, validate=True)
        actual = _scrypt(password, salt, int(n), int(r), int(p))
    except (ValueError, TypeError, AttributeError, binascii.Error, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


def totp(secret_b32: str, step: int) -> str:
    key = base64.b32decode(secret_b32, casefold=True)
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{value % 10**6:06d}"


def matching_step(secret_b32: str, code: str, now: float) -> int | None:
    if not (isinstance(code, str) and len(code) == 6 and code.isascii() and code.isdigit()):
        return None
    current = int(now // 30)
    for step in (current - 1, current, current + 1):
        if hmac.compare_digest(totp(secret_b32, step), code):
            return step
    return None


def recovery_hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _sign(key: str, expiry: int) -> str:
    return hmac.new(key.encode("utf-8"), str(expiry).encode("ascii"), hashlib.sha256).hexdigest()


def make_session(key: str, now: float, ttl: int = 8 * 3600) -> str:
    expiry = int(now) + ttl
    return f"{expiry}.{_sign(key, expiry)}"


def session_expiry(key: str, value: str, now: float) -> int | None:
    try:
        expiry_s, sig = value.split(".")
        expiry = int(expiry_s)
    except (ValueError, AttributeError):
        return None
    if str(expiry) != expiry_s:
        return None
    if not hmac.compare_digest(_sign(key, expiry).encode("ascii"), sig.encode("utf-8")):
        return None
    if now > expiry:
        return None
    return expiry
