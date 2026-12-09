"""
playlists.py (routes) - manual playlists and the folder playlist switch.

GET  /playlists                    manual playlists (active first, then archived)
POST /playlists                    create one: {"name": "...", "notes": "..."}
GET  /playlists/{id}               one playlist with its tracks in order
POST /playlists/{id}               change name, status (active/archived), sync, notes
PUT  /playlists/{id}/tracks        set the whole track order: {"song_ids": [...]}
POST /playlists/{id}/tracks        add tracks at the end: {"song_ids": [...]}
GET  /playlists/{id}/file          the playlist's .m3u8 as it is written to _PLAYLISTS
GET  /folder-playlists             every folder that can have a generated playlist
POST /folder-playlists             switch one on or off: {"folder": "...", "playlist": true}

Playlists are archived, never deleted. Every change rewrites the affected
.m3u8 files (services/playlists.write_all).
Authentication is applied by the central router in routes/__init__.py.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app import db
from app.config import Settings
from app.routes.deps import SONG_ID_PATTERN, get_settings
from app.services import playlists

router = APIRouter(tags=["playlists"])


class NewPlaylist(BaseModel):
    name: str = Field(max_length=150)
    notes: Optional[str] = None


class PlaylistChange(BaseModel):
    name: Optional[str] = Field(None, max_length=150)
    status: Optional[str] = Field(None, pattern=r"^(active|archived)$")
    sync: Optional[bool] = None
    notes: Optional[str] = None


class SongIds(BaseModel):
    song_ids: list[str] = Field(max_length=20000)


class FolderFlag(BaseModel):
    folder: str
    playlist: bool


def _run(settings: Settings, action, *args, **kwargs):
    """Run a change, answer its error as HTTP, then rewrite the playlist files."""
    try:
        result = action(settings.db_path, *args, **kwargs)
    except playlists.PlaylistError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    playlists.write_all(settings.library_dir, settings.db_path)
    return result


def _check_ids(song_ids: list[str]) -> None:
    for song_id in song_ids:
        if not re.fullmatch(SONG_ID_PATTERN, song_id):
            raise HTTPException(status_code=400, detail=f"{song_id[:20]!r} is not a song ID.")


@router.get("/playlists")
def list_playlists(settings: Settings = Depends(get_settings)) -> list[dict[str, Any]]:
    """Manual playlists with their file path, sync state and track count."""
    return playlists.list_playlists(settings.db_path)


@router.post("/playlists", status_code=201)
def create_playlist(body: NewPlaylist, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    """Create an empty playlist (active, sync on)."""
    playlist_id = _run(settings, playlists.create_playlist, body.name, body.notes)
    return playlists.get_playlist(settings.db_path, playlist_id)


def _get(settings: Settings, playlist_id: int) -> dict[str, Any]:
    try:
        return playlists.get_playlist(settings.db_path, playlist_id)
    except playlists.PlaylistError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


@router.get("/playlists/{playlist_id}")
def get_playlist(playlist_id: int = Path(ge=1), settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    """One playlist and its entries. `in_file` is false for tracks no longer active."""
    return _get(settings, playlist_id)


@router.post("/playlists/{playlist_id}")
def update_playlist(body: PlaylistChange, playlist_id: int = Path(ge=1),
                    settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    """Rename, archive/unarchive, switch sync, or change notes. Fields left out are kept."""
    _run(settings, playlists.update_playlist, playlist_id, name=body.name, status=body.status,
         sync=body.sync, notes=body.notes)
    return _get(settings, playlist_id)


@router.put("/playlists/{playlist_id}/tracks")
def set_tracks(body: SongIds, playlist_id: int = Path(ge=1),
               settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    """Replace the whole list (reorder, remove). New entries must be active tracks."""
    _check_ids(body.song_ids)
    _run(settings, playlists.set_tracks, playlist_id, body.song_ids)
    return _get(settings, playlist_id)


@router.post("/playlists/{playlist_id}/tracks")
def add_tracks(body: SongIds, playlist_id: int = Path(ge=1),
               settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    """Add active tracks at the end. A track may appear more than once."""
    _check_ids(body.song_ids)
    _run(settings, playlists.set_tracks, playlist_id, body.song_ids, append=True)
    return _get(settings, playlist_id)


@router.get("/playlists/{playlist_id}/file")
def playlist_file(playlist_id: int = Path(ge=1), settings: Settings = Depends(get_settings)) -> Response:
    """The playlist's .m3u8 content, as written to _PLAYLISTS."""
    playlist = _get(settings, playlist_id)
    with db.connect(settings.db_path) as conn:
        content = playlists.wanted_files(conn).get(playlist["file"], "")
    filename = playlist["file"].rsplit("/", 1)[-1]
    return Response(content=content.encode("utf-8"), media_type="audio/x-mpegurl",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{_quote(filename)}"})


def _quote(text: str) -> str:
    return quote(text, safe="")


@router.get("/folder-playlists")
def list_folder_playlists(settings: Settings = Depends(get_settings)) -> list[dict[str, Any]]:
    """Every folder (except _ARCHIVE and _INTAKE) with its playlist flag and active track count."""
    return playlists.folder_playlists(settings.db_path)


@router.post("/folder-playlists")
def set_folder_playlist(body: FolderFlag, settings: Settings = Depends(get_settings)) -> dict[str, str]:
    """Turn one folder's generated playlist on or off."""
    _run(settings, playlists.set_folder_flag, body.folder, body.playlist)
    return {"folder": body.folder, "playlist": "on" if body.playlist else "off"}
