"""
tracks.py (routes) - reading the library.

GET /tracks              list tracks, with optional search and filters
GET /tracks/{song_id}    one track's details

Every track is a row of the v_tracks view: the tracks table plus the computed
filename, path, albumartist, top_folder, folder_sync and comment_tag.

Read-only for now. Editing, archiving and deleting come with the tag writer.
Authentication is applied by the central router in routes/__init__.py.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query

from app import db
from app.config import Settings
from app.routes.deps import get_settings, get_track_or_404

router = APIRouter(tags=["tracks"])

STATUS_DESCRIPTION = "intake, active, archived, deleted, or all. Default: everything except deleted"


@router.get("/tracks")
def list_tracks(
    q: Optional[str] = Query(None, max_length=200, description="Search title, artist, album, folder, song ID"),
    folder: Optional[str] = Query(None, description="Folder path; includes subfolders"),
    status: Optional[str] = Query(None, pattern=r"^(intake|active|archived|deleted|all)$",
                                  description=STATUS_DESCRIPTION),
    genre: Optional[str] = Query(None, description='Genre name, or "(none)"'),
    album: Optional[str] = Query(None, description='Album name, or "(none)"'),
    settings: Settings = Depends(get_settings),
) -> list[dict[str, Any]]:
    """Tracks matching every filter given, sorted by path."""
    return db.list_tracks(settings.db_path, search=q, folder=folder, status=status,
                          genre=genre, album=album)


@router.get("/tracks/{song_id}")
def get_track(track: dict[str, Any] = Depends(get_track_or_404)) -> dict[str, Any]:
    """One track's details (404 if the song ID does not exist)."""
    return track
