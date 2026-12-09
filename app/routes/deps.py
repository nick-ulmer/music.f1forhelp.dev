"""
deps.py - small helpers shared by several routers.

FastAPI "dependencies" are functions that a route can ask for in its signature
(`settings: Settings = Depends(get_settings)`). FastAPI calls them for each
request and passes the result in.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Path, Request

from app import db
from app.config import Settings

# A song ID is 4 lowercase hex digits, e.g. "05ce".
SONG_ID_PATTERN = r"^[0-9a-f]{4}$"


def get_settings(request: Request) -> Settings:
    """The Settings object created at startup (stored on the app in main.py)."""
    return request.app.state.settings


def get_track_or_404(
    request: Request,
    song_id: str = Path(pattern=SONG_ID_PATTERN, description="4-digit hex song ID, e.g. 05ce"),
) -> dict[str, Any]:
    """
    Load the track named by the `{song_id}` part of the URL, or answer 404.

    Used as `track: dict = Depends(get_track_or_404)`.
    """
    track = db.get_track(get_settings(request).db_path, song_id)
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found")
    return track
