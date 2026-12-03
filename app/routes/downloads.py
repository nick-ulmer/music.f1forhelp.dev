"""
downloads.py (routes) - getting audio files OUT of the server.

GET /tracks/{id}/download    one audio file (supports HTTP Range for resuming)
GET /downloads/zip?ids=1,2   a zip of chosen tracks, or everything if omitted
GET /database                a consistent copy of the SQLite database file (.db)
GET /database.csv            the whole tracks table as a CSV file

These are separate from tracks.py because they return files, not JSON, and are
what the future sync app will call most.

Authentication is applied by the central router in routes/__init__.py.
"""

from __future__ import annotations

import csv
import io
import logging
import mimetypes
import os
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


@router.get("/tracks/{track_id}/download")
def download_track(
    track: dict[str, Any] = Depends(get_track_or_404),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Download one audio file. Supports HTTP Range, so interrupted downloads can resume."""
    path = library.resolve_library_file(settings.music_dir, track["file_path"])
    if path is None:
        raise HTTPException(status_code=404, detail="The file is missing on disk")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    # FileResponse(filename=...) sets Content-Disposition: attachment, encoding
    # non-ASCII names correctly.
    return FileResponse(path, media_type=media_type, filename=path.name)


@router.get("/downloads/zip")
def download_zip(
    ids: Optional[str] = Query(None, description="Comma-separated track ids; omit for everything"),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    """Stream a zip of the chosen tracks (or the whole library) with folders preserved."""
    selected: Optional[list[int]] = None
    if ids:
        try:
            selected = [int(part) for part in ids.split(",") if part.strip()]
        except ValueError:
            raise HTTPException(status_code=400, detail="ids must be comma-separated integers")

    files = []
    for track in db.list_tracks(settings.db_path, ids=selected):
        path = library.resolve_library_file(settings.music_dir, track["file_path"])
        if path is None:
            logger.warning("Skipping track %s in zip: file missing on disk", track["id"])
            continue
        files.append((path, track["file_path"]))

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
    Download a snapshot of the SQLite database as library.db.

    The snapshot is written to a temporary file next to the real database and
    deleted as soon as the download finishes.
    """
    descriptor, temp_name = tempfile.mkstemp(
        prefix="export-", suffix=".sqlite3", dir=settings.db_dir
    )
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
    Download the whole tracks table as CSV (one row per track, every column).

    The file starts with a byte-order mark so Excel opens non-English titles
    correctly.
    """
    tracks = db.list_tracks(settings.db_path)
    columns = list(tracks[0].keys()) if tracks else db.TRACK_COLUMNS

    def generate():
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=columns)
        yield "\ufeff"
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
