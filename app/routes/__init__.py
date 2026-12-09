"""
routes package - the single place where every endpoint is assembled.

Layout
------
    pages.py      HTML page + login/logout + /health                (browser side)
    ingest.py     POST /ingest, GET /jobs, GET /jobs/{id}, POST /jobs/{id}/cancel
    tracks.py     GET /tracks, GET/POST/DELETE /tracks/{song_id},
                  GET /tracks/{song_id}/cover,
                  POST /covers/fetch
    library.py    GET /folders, GET /genres, GET /albums
    downloads.py  GET /tracks/{song_id}/download, GET /downloads/zip,
                  GET /database, GET /database.csv
    playlists.py  /playlists..., /folder-playlists
    deps.py       small shared helpers (settings lookup, "track or 404")

How they are combined
---------------------
`api_router` groups the JSON/file routers and applies `require_auth` to ALL of
them in one place, so no individual endpoint can forget to be protected.
`router` is the final router that main.py mounts: the pages (which handle their
own login redirects) plus `api_router`.

There is deliberately no "/api" prefix: this service IS the API, and the HTML
page is the only exception (it is just the front door at "/").

To add a new group of endpoints: create a file here with its own
`router = APIRouter(tags=["..."])`, then add one `include_router` line below.
"""

from fastapi import APIRouter, Depends

from app.auth import require_auth
from app.routes import downloads, ingest, library, pages, playlists, tracks

# Every endpoint in this router requires a login cookie or a bearer token.
api_router = APIRouter(dependencies=[Depends(require_auth)])
api_router.include_router(ingest.router)
api_router.include_router(tracks.router)
api_router.include_router(library.router)
api_router.include_router(downloads.router)
api_router.include_router(playlists.router)

# What main.py mounts: browser pages + the protected API groups.
router = APIRouter()
router.include_router(pages.router)
router.include_router(api_router)
