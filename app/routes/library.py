"""
library.py (routes) - the library's structure: folders, genres, albums.

GET /folders    every folder with its settings and track counts
GET /genres     every genre with its track count
GET /albums     every album with its album artist and track count

Counts leave out deleted tracks. Authentication is applied by the central
router in routes/__init__.py.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app import db
from app.config import Settings
from app.routes.deps import get_settings

router = APIRouter(tags=["library"])


@router.get("/folders")
def list_folders(settings: Settings = Depends(get_settings)) -> list[dict[str, Any]]:
    """Folders sorted by path. `direct` = tracks in the folder, `total` = including subfolders."""
    return db.list_folders(settings.db_path)


@router.get("/genres")
def list_genres(settings: Settings = Depends(get_settings)) -> list[dict[str, Any]]:
    """Genres sorted by name."""
    return db.list_genres(settings.db_path)


@router.get("/albums")
def list_albums(settings: Settings = Depends(get_settings)) -> list[dict[str, Any]]:
    """Albums sorted by name."""
    return db.list_albums(settings.db_path)
