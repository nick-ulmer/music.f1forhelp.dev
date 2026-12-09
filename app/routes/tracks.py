"""
tracks.py (routes) - reading the library.

GET    /tracks                  list tracks, with optional search and filters
GET    /tracks/{song_id}        one track's details
POST   /tracks/{song_id}        edit a track (fields, folder, cover) in one step
DELETE /tracks/{song_id}        delete the file, keep the row as 'deleted'
GET    /tracks/{song_id}/cover  the embedded cover image
POST   /covers/fetch            a cover (JPEG) from an image or video link, for preview

Every track is a row of the v_tracks view: the tracks table plus the computed
filename, path, albumartist, top_folder, folder_sync and comment_tag.

Archiving and moving back to _INTAKE are edits that change the folder; the
status follows the folder (see services/editor.py). After an edit or delete
the playlist files are rewritten (services/playlists.py).
Authentication is applied by the central router in routes/__init__.py.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app import db
from app.config import Settings
from app.routes.deps import get_settings, get_track_or_404
from app.services import covers, editor, playlists
from app.services.ytdlp import validate_url
from app.services.errors import IngestError

router = APIRouter(tags=["tracks"])

# Fields the editor sends (same names as the tracks table).
EDIT_FIELDS = ("title", "artist", "album", "genre", "year", "track", "disc",
               "comment", "source_url", "notes")

STATUS_DESCRIPTION = "intake, active, archived, deleted, or all. Default: everything except deleted"


@router.get("/tracks")
def list_tracks(
    q: Optional[str] = Query(None, max_length=200, description="Search title, artist, album, folder, song ID"),
    folder: Optional[str] = Query(None, description='Folder path; includes subfolders. "(no-archive)" = everything except _ARCHIVE'),
    status: Optional[str] = Query(None, pattern=r"^(intake|active|archived|deleted|all)$",
                                  description=STATUS_DESCRIPTION),
    genre: Optional[str] = Query(None, description='Genre name, or "(none)"'),
    album: Optional[str] = Query(None, description='Album name, or "(none)"'),
    sort: str = Query("path", pattern=r"^(path|added|updated|title|artist|album|folder|length)$",
                      description="path (default), added / updated (newest first), title, artist, album, folder, length (longest first)"),
    settings: Settings = Depends(get_settings),
) -> list[dict[str, Any]]:
    """Tracks matching every filter given, in the chosen order."""
    return db.list_tracks(settings.db_path, search=q, folder=folder, status=status,
                          genre=genre, album=album, sort=sort)


@router.get("/tracks/{song_id}")
def get_track(track: dict[str, Any] = Depends(get_track_or_404)) -> dict[str, Any]:
    """One track's details (404 if the song ID does not exist)."""
    return track


@router.get("/tracks/{song_id}/cover")
def get_cover(track: dict[str, Any] = Depends(get_track_or_404),
              settings: Settings = Depends(get_settings)) -> Response:
    """The cover image embedded in the file (404 if there is none)."""
    if track["status"] == "deleted":
        raise HTTPException(status_code=404, detail="Deleted tracks have no file")
    found = covers.read_cover(settings.library_dir / track["path"])
    if found is None:
        raise HTTPException(status_code=404, detail="No cover art")
    data, mime = found
    return Response(content=data, media_type=mime, headers={"Cache-Control": "no-store"})


class CoverLink(BaseModel):
    url: str = Field(description="An image link, or a video link (its thumbnail is used)")


@router.post("/covers/fetch", response_class=Response,
             responses={200: {"content": {"image/jpeg": {}}}})
def fetch_cover(body: CoverLink) -> Response:
    """
    Fetch a cover from a link and return it as JPEG. Nothing is saved: the
    editor shows it as a preview and sends it with the edit on Submit.
    """
    try:
        url = validate_url(body.url)
        data = covers.fetch_cover(url)
    except (IngestError, covers.CoverError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post(
    "/tracks/{song_id}",
    openapi_extra={"requestBody": {"content": {"multipart/form-data": {"schema": {
        "type": "object",
        "properties": {
            **{name: {"type": "string"} for name in EDIT_FIELDS},
            "folder": {"type": "string", "description": "New folder; leave out to keep the current one"},
            "cover_action": {"type": "string", "enum": ["keep", "replace", "remove"]},
            "cover": {"type": "string", "format": "binary", "description": "New cover (cover_action=replace)"},
        }}}}}},
)
async def edit_track(
    request: Request,
    track: dict[str, Any] = Depends(get_track_or_404),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """
    Edit one track in a single step (multipart form): fields, folder (status
    follows the folder) and cover. A field left out keeps its value; a field
    sent empty is cleared. The file is re-tagged and moved; if anything fails,
    nothing changes.
    """
    # The form is read directly: FastAPI's Form() parameters turn an empty
    # field into "not sent", which would make clearing a field impossible.
    form = await request.form()
    changes = {name: form.get(name) for name in EDIT_FIELDS}
    changes = {k: v for k, v in changes.items() if isinstance(v, str)}
    folder = form.get("folder") if isinstance(form.get("folder"), str) else None
    cover_action = form.get("cover_action") or "keep"
    jpeg: Optional[bytes] = None
    try:
        if cover_action == "replace":
            cover = form.get("cover")
            if cover is None or isinstance(cover, str):
                raise editor.EditError("Choose a cover image.")
            raw = await cover.read(covers.MAX_IMAGE_BYTES + 1)
            jpeg = await run_in_threadpool(covers.to_jpeg, raw)
        result = await run_in_threadpool(editor.edit_track, settings, track["song_id"], changes,
                                         folder, cover_action, jpeg)
    except covers.CoverError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except editor.EditError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    # Paths, titles or status may have changed: bring the playlist files in line.
    await run_in_threadpool(playlists.write_all, settings.library_dir, settings.db_path)
    return result


@router.delete("/tracks/{song_id}")
def delete_track(track: dict[str, Any] = Depends(get_track_or_404),
                 settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    """Delete the file; the row stays with status 'deleted'. Cannot be undone."""
    try:
        result = editor.delete_track(settings, track["song_id"])
    except editor.EditError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    playlists.write_all(settings.library_dir, settings.db_path)
    return result
