"""
pages.py - the HTML side: login page, main page, logout and health check.

(The API documentation page, /docs, is provided by FastAPI itself and is public;
see main.py. The endpoints it documents still require authentication.)

The pages themselves are plain static HTML files in app/web/pages/. All the
dynamic behaviour happens in the browser: app.js calls the JSON endpoints
(/tracks, /folders, /genres, /albums, ...), which are defined in the other routers.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import FileResponse, RedirectResponse, Response

from app.auth import SESSION_KEY, is_authenticated, password_is_valid

router = APIRouter()

PAGES_DIR = Path(__file__).resolve().parent.parent / "web" / "pages"


def _redirect(location: str) -> RedirectResponse:
    # 303 "See Other" makes the browser follow up with a GET, which is what we
    # want after a form POST.
    return RedirectResponse(location, status_code=303)


@router.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    """Unauthenticated liveness check (used by the Docker health check)."""
    return {"status": "ok"}


@router.get("/", include_in_schema=False)
def index(request: Request) -> Response:
    """The main page. Visitors who are not logged in are sent to /login."""
    if not is_authenticated(request):
        return _redirect("/login")
    return FileResponse(PAGES_DIR / "index.html")


@router.get("/login", include_in_schema=False)
def login_page(request: Request) -> Response:
    if is_authenticated(request):
        return _redirect("/")
    return FileResponse(PAGES_DIR / "login.html")


@router.post("/login", include_in_schema=False)
async def login_submit(request: Request, password: str = Form("")) -> Response:
    """Check the password; on success mark this browser session as logged in."""
    if not password_is_valid(request.app.state.settings, password):
        # A short pause makes password guessing slow without any extra machinery.
        await asyncio.sleep(1)
        return _redirect("/login?error=1")
    request.session[SESSION_KEY] = True
    return _redirect("/")


@router.post("/logout", include_in_schema=False)
def logout(request: Request) -> Response:
    request.session.clear()
    return _redirect("/login")
