"""
tracks.py (routes) - the library: list, inspect, delete.

GET    /tracks?q=...    list tracks (optional search)
GET    /tracks/{id}     one track's details
DELETE /tracks/{id}     delete a track (file + database row)

Authentication is applied by the central router in routes/__init__.py.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app import db
from app.config import Settings
from app.routes.deps import get_settings, get_track_or_404
from app.services import library

logger = logging.getLogger(__name__)

router = APIRouter(tags=["tracks"])


@router.get("/tracks")
def list_tracks(
    q: Optional[str] = Query(None, max_length=200, description="Filter by title, artist or album"),
    settings: Settings = Depends(get_settings),
) -> list[dict[str, Any]]:
    """All tracks, newest first."""
    return db.list_tracks(settings.db_path, search=q)


@router.get("/tracks/{track_id}")
def get_track(track: dict[str, Any] = Depends(get_track_or_404)) -> dict[str, Any]:
    """One track's details (404 if the id does not exist)."""
    return track


@router.delete("/tracks/{track_id}", status_code=204)
def delete_track(
    track: dict[str, Any] = Depends(get_track_or_404),
    settings: Settings = Depends(get_settings),
) -> None:
    """Delete the audio file and its database row."""
    path = settings.music_dir / track["file_path"]
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.error("Could not delete %s: %s", path, exc)
        raise HTTPException(status_code=500, detail="Could not delete the file")

    db.delete_track(settings.db_path, track["id"])
    library.remove_empty_parents(path, settings.music_dir)
