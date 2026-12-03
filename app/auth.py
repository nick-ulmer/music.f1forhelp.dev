"""
auth.py - deliberately simple authentication.

Two ways in, either one is enough:

1. Browser: log in on /login with the single password from MUSIC_PASSWORD.
   The server then sets a signed session cookie (Starlette's SessionMiddleware).
2. Programs (the future Android app, curl): send the header
       Authorization: Bearer <API_TOKEN>
   This only works when API_TOKEN is set in the environment.

There are no user accounts. This is a personal server with one shared secret.
"""

from __future__ import annotations

import secrets
from typing import Optional

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings

# Key under which the "logged in" flag is stored in the session cookie.
SESSION_KEY = "authenticated"

# This object does NOT perform the check (require_auth below does). Its only job
# is to describe the bearer-token option in the OpenAPI schema, which makes the
# /docs page show an "Authorize" button and lock icons on protected endpoints.
# auto_error=False means "do not reject here": a request may instead be
# authenticated by the login cookie, and require_auth decides.
bearer_scheme = HTTPBearer(
    auto_error=False,
    description="API token from the API_TOKEN setting. Not needed if you are logged in with the browser.",
)


def constant_time_equals(a: str, b: str) -> bool:
    """
    Compare two strings without leaking, through timing, how many leading
    characters matched. Both are encoded to bytes first because
    secrets.compare_digest only accepts ASCII str, and passwords may not be.
    """
    return secrets.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def password_is_valid(settings: Settings, candidate: str) -> bool:
    """True if `candidate` matches the configured web password."""
    return constant_time_equals(candidate, settings.password)


def _bearer_token(request: Request) -> Optional[str]:
    """Extract the token from an 'Authorization: Bearer ...' header, if any."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() == "bearer" and token.strip():
        return token.strip()
    return None


def is_authenticated(request: Request) -> bool:
    """True if the request has a valid login session OR a valid bearer token."""
    settings: Settings = request.app.state.settings

    # Case 1: a browser that has logged in.
    if request.session.get(SESSION_KEY) is True:
        return True

    # Case 2: a program presenting the API token (only if one is configured).
    token = _bearer_token(request)
    if settings.api_token and token and constant_time_equals(token, settings.api_token):
        return True

    return False


def require_auth(
    request: Request,
    _credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> None:
    """
    FastAPI dependency for every API route: reject with 401 unless the request
    is authenticated. (The HTML pages handle this themselves so they can
    redirect to the login page instead of returning an error.)

    `_credentials` is unused here on purpose; declaring it registers the bearer
    scheme in the OpenAPI docs (see bearer_scheme above). The actual token check
    happens in is_authenticated().
    """
    if not is_authenticated(request):
        raise HTTPException(
            status_code=401,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
