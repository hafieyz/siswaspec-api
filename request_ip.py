"""The client IP the rate limiter and the salted visitor hashes key on.

Shared by main.py and admin.py (admin.py cannot import main: main imports it).
"""
from fastapi import Request
from slowapi.util import get_remote_address


# Trust Railway's proxy headers so the rate limiter keys on the real client IP.
# Without this every request looks like it comes from the edge and one visitor
# could exhaust the limit for everyone.
def client_ip(request: Request) -> str:
    fwd = request.headers.get('x-forwarded-for')
    if fwd:
        return fwd.split(',')[0].strip()
    return get_remote_address(request)
