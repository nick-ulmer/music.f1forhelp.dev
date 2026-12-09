"""
main.py - builds the FastAPI application.

`create_app()` is a factory: uvicorn calls it (see the Dockerfile CMD, which uses
`--factory`).
There is intentionally no module-level `app`, so importing this file never
requires environment variables to be set.
"""

from __future__ import annotations

import logging
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import routes
from app.config import Settings
from app.db import check_db
from app.jobs import JobManager
from app.services import intake, playlists

WEB_DIR = Path(__file__).resolve().parent / "web"

# How long a browser login lasts (30 days).
SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 30


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Build the app. Settings are read from the environment unless given."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = settings or Settings.from_env()

    # Refuse to start unless library.db is where it should be, with the right
    # schema version. The server never creates a library by itself.
    check_db(settings.db_path)
    logging.getLogger(__name__).info("Library: %s", settings.library_dir)

    # _INTAKE must exist; its .tmp scratch folder is cleared of anything a crash
    # left behind. Safe: nothing is running yet.
    settings.intake_dir.mkdir(exist_ok=True)
    shutil.rmtree(settings.incoming_dir, ignore_errors=True)
    settings.incoming_dir.mkdir(exist_ok=True)
    # The editor's work folder is never cleared automatically (see editor.py).
    settings.edit_dir.mkdir(exist_ok=True)
    leftovers = sorted(p.name for p in settings.edit_dir.iterdir())
    if leftovers:
        logging.getLogger(__name__).warning(
            "%s is not empty: an edit was interrupted. Check these files by hand: %s",
            settings.edit_dir, ", ".join(leftovers))

    # Bring _PLAYLISTS/ in line with the database (also picks up changes made
    # in DB Browser while the server was stopped).
    playlists.write_all(settings.library_dir, settings.db_path)

    jobs = JobManager(lambda job: intake.ingest_url(job, settings))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        jobs.start()   # background download worker
        yield
        jobs.stop()

    # The interactive docs page (/docs) and its schema (/openapi.json) are public.
    # They only DESCRIBE the endpoints; calling an endpoint still requires a login
    # cookie or bearer token (see auth.py). /redoc, the alternative docs page, is off.
    app = FastAPI(
        title="Music Server",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
        openapi_url="/openapi.json",
    )
    app.state.settings = settings
    app.state.jobs = jobs

    # Signed-cookie sessions. "lax" stops other sites from making the browser
    # send the cookie on cross-site POSTs; https_only is for when HTTPS is used.
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie="music_session",
        max_age=SESSION_MAX_AGE_SECONDS,
        same_site="lax",
        https_only=settings.cookie_secure,
    )

    # One central router (see routes/__init__.py) holds every endpoint: the HTML
    # pages plus the authenticated API groups. No "/api" prefix on purpose.
    app.include_router(routes.router)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    return app
