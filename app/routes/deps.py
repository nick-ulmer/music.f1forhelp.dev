"""
deps.py - small helpers shared by several routers.

FastAPI "dependencies" are functions that a route can ask for in its signature
(`settings: Settings = Depends(get_settings)`). FastAPI calls them for each
request and passes the result in. Keeping them here avoids copying the same
lookup code into every router file.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

from app import db
from app.config import Settings


def get_settings(request: Request) -> Settings:
    """The Settings object created at startup (stored on the app in main.py)."""
    return request.app.state.settings


def get_track_or_404(track_id: int, request: Request) -> dict[str, Any]:
    """
    Load the track named by the `{track_id}` part of the URL, or answer 404.

    Used as `track: dict = Depends(get_track_or_404)`; FastAPI fills `track_id`
    from the URL path automatically because the parameter names match.
    """
    track = db.get_track(get_settings(request).db_path, track_id)
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found")
    return track
