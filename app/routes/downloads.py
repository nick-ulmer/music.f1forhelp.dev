"""
downloads.py (routes) - getting files OUT of the server.

GET /tracks/{song_id}/download   one audio file (supports HTTP Range for resuming)
GET /downloads/zip               a zip of the tracks matching the filters (or ids)
GET /database                    a consistent copy of library.db
GET /database.csv                every track (v_tracks) as a CSV file

These are separate from tracks.py because they return files, not JSON, and are
what the sync app will call most.

Authentication is applied by the central router in routes/__init__.py.
"""

from __future__ import annotations

import csv
import io
import logging
import mimetypes
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from app import db
from app.config import Settings
from app.routes.deps import get_settings, get_track_or_404
from app.services import library
from app.services.zipstream import stream_zip

logger = logging.getLogger(__name__)

router = APIRouter(tags=["downloads"])

_SONG_ID = re.compile(r"^[0-9a-f]{4}$")


@router.get("/tracks/{song_id}/download")
def download_track(
    track: dict[str, Any] = Depends(get_track_or_404),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Download one audio file. Supports HTTP Range, so interrupted downloads can resume."""
    path = library.resolve_library_file(settings.library_dir, track["path"])
    if path is None:
        raise HTTPException(status_code=404, detail="The file is missing on disk")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    # FileResponse(filename=...) sets Content-Disposition: attachment, encoding
    # non-ASCII names correctly.
    return FileResponse(path, media_type=media_type, filename=path.name)


@router.get("/downloads/zip")
def download_zip(
    ids: Optional[str] = Query(None, description="Comma-separated song IDs, e.g. 0001,05cd"),
    q: Optional[str] = Query(None, max_length=200, description="Same search as GET /tracks"),
    folder: Optional[str] = Query(None, description='Folder path; includes subfolders. "(no-archive)" = everything except _ARCHIVE'),
    status: Optional[str] = Query(None, pattern=r"^(intake|active|archived|deleted|all)$"),
    genre: Optional[str] = Query(None),
    album: Optional[str] = Query(None),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    """
    Stream a zip with folders preserved. Takes the same filters as GET /tracks;
    with no filters it is the whole library except deleted tracks.
    """
    selected: Optional[list[str]] = None
    if ids:
        selected = [part.strip() for part in ids.split(",") if part.strip()]
        if not all(_SONG_ID.match(s) for s in selected):
            raise HTTPException(status_code=400, detail="ids must be comma-separated 4-digit hex song IDs")

    files = []
    for track in db.list_tracks(settings.db_path, search=q, folder=folder, status=status,
                                genre=genre, album=album, ids=selected):
        path = library.resolve_library_file(settings.library_dir, track["path"])
        if path is None:
            logger.warning("Skipping track %s in zip: file missing on disk", track["song_id"])
            continue
        files.append((path, track["path"]))

    if not files:
        raise HTTPException(status_code=404, detail="No downloadable tracks")

    return StreamingResponse(
        stream_zip(files),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="music-library.zip"'},
    )


@router.get("/database")
def download_database(settings: Settings = Depends(get_settings)) -> FileResponse:
    """
    Download a snapshot of library.db.

    The snapshot is written to a temporary file outside the library folder and
    deleted as soon as the download finishes.
    """
    descriptor, temp_name = tempfile.mkstemp(prefix="library-export-", suffix=".db")
    os.close(descriptor)
    try:
        db.backup_to(settings.db_path, Path(temp_name))
    except Exception:
        os.unlink(temp_name)
        raise
    return FileResponse(
        temp_name,
        media_type="application/vnd.sqlite3",
        filename="library.db",
        background=BackgroundTask(os.unlink, temp_name),
    )


@router.get("/database.csv")
def download_database_csv(settings: Settings = Depends(get_settings)) -> StreamingResponse:
    """
    Every track (deleted ones included) as CSV, one row per track, with the
    computed columns of v_tracks. Starts with a byte-order mark so Excel opens
    non-English titles correctly.
    """
    tracks = db.list_tracks(settings.db_path, status="all")
    columns = list(tracks[0].keys()) if tracks else ["song_id"]

    def generate():
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=columns)
        yield "﻿"
        writer.writeheader()
        for track in tracks:
            writer.writerow(track)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()
        # The header row was written before the loop; flush it if there are no tracks.
        if not tracks:
            yield buffer.getvalue()

    return StreamingResponse(
        generate(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="library.csv"'},
    )
