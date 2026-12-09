"""
editor.py - editing one track: its fields, folder (and so its status), cover
art, and deleting it. Intake review and editing are the same thing.

Status follows the folder:
  _INTAKE            -> intake
  _ARCHIVE/...       -> archived
  any other folder   -> active

Folder choices: any library folder (not _ARCHIVE or _INTAKE ones), _INTAKE
itself (to review again later), _ARCHIVE/_Misc (the only archive target), and
the folder the track is already in. Changing the folder needs title, artist
and genre filled in.

Deleting removes the file and keeps the row with status 'deleted'. Deleted
tracks cannot be edited or restored.

One edit is all or nothing
--------------------------
The new file is prepared as a COPY in _INTAKE/.edit (tags and cover written
there), then swapped into place, and only then is the database committed.
The original file is kept until the commit has succeeded:
  * same path:      original -> .edit/<id>.old.<ext>, copy -> path, commit,
                    then the .old file is removed
  * new path:       copy -> new path, commit, then the original is removed
If anything fails before the commit, the database is rolled back and the
original file is put back where it was. _INTAKE/.edit is never cleared
automatically: anything left there after a crash is reported at startup.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Optional

from app import db
from app.config import Settings
from app.services import covers, tagwriter

logger = logging.getLogger(__name__)

INTAKE_FOLDER = "_INTAKE"
ARCHIVE_TARGET = "_ARCHIVE/_Misc"

# Text fields the editor can change, in form order.
TEXT_FIELDS = ("title", "artist", "album", "genre", "year", "track", "disc",
               "comment", "source_url", "notes")


class EditError(Exception):
    """A user-facing problem with an edit. `status` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def status_for_folder(folder: str) -> str:
    if folder == INTAKE_FOLDER or folder.startswith(INTAKE_FOLDER + "/"):
        return "intake"
    if folder == "_ARCHIVE" or folder.startswith("_ARCHIVE/"):
        return "archived"
    return "active"


def folder_choices(conn: sqlite3.Connection, current: Optional[str] = None) -> list[str]:
    """The folders a track may be moved to (see the module notes)."""
    paths = [r[0] for r in conn.execute(
        "SELECT path FROM folders WHERE kind NOT IN ('archive', 'intake') ORDER BY path COLLATE NOCASE")]
    allowed = set(paths) | {INTAKE_FOLDER, ARCHIVE_TARGET}
    if current:
        allowed.add(current)
    return sorted(allowed, key=str.casefold)


def _clean(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _validate(conn: sqlite3.Connection, track: dict[str, Any], changes: dict[str, Optional[str]],
              folder: Optional[str]) -> tuple[dict[str, Any], str]:
    """
    Merge `changes` into the current values and check them.
    A field missing from `changes` keeps its current value; "" clears it.
    Returns (new values, new folder).
    """
    values: dict[str, Any] = {name: track[name] for name in TEXT_FIELDS}
    for name, raw in changes.items():
        if raw is not None:
            values[name] = _clean(raw)

    if not values["title"]:
        raise EditError("Title is required.")
    if values["year"] is not None:
        if not (len(values["year"]) == 4 and values["year"].isdigit()):
            raise EditError("Year must be 4 digits.")
    for name in ("track", "disc"):
        if values[name] is not None:
            text = str(values[name])
            if not text.isdigit() or int(text) < 1:
                raise EditError(f"{name.capitalize()} must be a whole number of 1 or more.")
            values[name] = int(text)
    if values["album"] is not None and conn.execute(
            "SELECT 1 FROM albums WHERE name = ?", (values["album"],)).fetchone() is None:
        raise EditError(f"Album {values['album']!r} is not in the albums table.")
    if values["genre"] is not None and conn.execute(
            "SELECT 1 FROM genres WHERE name = ?", (values["genre"],)).fetchone() is None:
        raise EditError(f"Genre {values['genre']!r} is not in the genres table.")

    new_folder = _clean(folder) or track["folder"]
    if new_folder != track["folder"]:
        if new_folder not in folder_choices(conn, track["folder"]):
            raise EditError(f"Folder {new_folder!r} is not a folder tracks can be moved to.")
        missing = [n for n in ("title", "artist", "genre") if not values[n]]
        if missing:
            raise EditError("Fill in " + ", ".join(missing) + " before changing the folder.")
    return values, new_folder


def _paths(settings: Settings, song_id: str, extension: str) -> tuple[Path, Path]:
    settings.edit_dir.mkdir(parents=True, exist_ok=True)
    return (settings.edit_dir / f"{song_id}.new.{extension}",
            settings.edit_dir / f"{song_id}.old.{extension}")


def edit_track(
    settings: Settings,
    song_id: str,
    changes: dict[str, Optional[str]],
    folder: Optional[str],
    cover_action: str = "keep",
    cover_jpeg: Optional[bytes] = None,
) -> dict[str, Any]:
    """
    Apply one edit: new field values, maybe a new folder, maybe a new or removed
    cover. All or nothing (see the module notes). Returns the updated track.

    cover_action: "keep", "replace" (with cover_jpeg) or "remove".
    """
    if cover_action not in ("keep", "replace", "remove"):
        raise EditError("cover_action must be keep, replace or remove.")
    if cover_action == "replace" and not cover_jpeg:
        raise EditError("No cover image was given.")

    library = settings.library_dir
    with db.connect(settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")  # one writer at a time (intake uses this too)
        row = conn.execute("SELECT * FROM v_tracks WHERE song_id = ?", (song_id,)).fetchone()
        if row is None:
            raise EditError("Track not found.", 404)
        track = dict(row)
        if track["status"] == "deleted":
            raise EditError("Deleted tracks cannot be edited.", 409)
        old_path = library / track["path"]
        if not old_path.is_file():
            raise EditError(f"The file is missing: {track['path']}", 409)

        values, new_folder = _validate(conn, track, changes, folder)
        conn.execute(
            f"""UPDATE tracks SET {', '.join(f'{n} = ?' for n in TEXT_FIELDS)},
                                  folder = ?, status = ?
                WHERE song_id = ?""",
            (*[values[n] for n in TEXT_FIELDS], new_folder, status_for_folder(new_folder), song_id),
        )
        new_row = dict(conn.execute("SELECT * FROM v_tracks WHERE song_id = ?", (song_id,)).fetchone())
        target = library / new_row["path"]
        # Same file: same path, or only the letter case differs on a
        # case-insensitive file system (Windows testing).
        in_place = target == old_path or (target.exists() and os.path.samefile(target, old_path))
        if not in_place and target.exists():
            raise EditError(f"Another file already exists at {new_row['path']}", 409)

        staged, backup = _paths(settings, song_id, track["extension"])
        placed = backed_up = False
        try:
            shutil.copy2(old_path, staged)
            tagwriter.write_tags(staged, new_row)
            if cover_action == "replace":
                covers.write_cover(staged, cover_jpeg)
            elif cover_action == "remove":
                covers.write_cover(staged, None)
            facts = tagwriter.audio_facts(staged)
            size, digest = staged.stat().st_size, tagwriter.sha256_file(staged)

            if in_place:
                os.replace(old_path, backup)
                backed_up = True
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged, target)
            placed = True

            conn.execute(
                """UPDATE tracks SET size_bytes = ?, sha256 = ?, duration_s = ?, bitrate_kbps = ?,
                                     has_cover_art = ?, updated_at = ? WHERE song_id = ?""",
                (size, digest, facts["duration_s"], facts["bitrate_kbps"], facts["has_cover_art"],
                 db.now_utc_iso(), song_id),
            )
            conn.commit()
        except BaseException as exc:
            conn.rollback()
            if placed:
                target.unlink(missing_ok=True)
            if backed_up:
                os.replace(backup, old_path)
            staged.unlink(missing_ok=True)
            if isinstance(exc, (tagwriter.TagWriteError, covers.CoverError)):
                raise EditError(str(exc), 500) from exc
            if isinstance(exc, OSError):
                raise EditError(f"A file operation failed ({exc}). Nothing was changed.", 500) from exc
            if isinstance(exc, sqlite3.OperationalError):
                raise EditError(f"The database is busy or locked ({exc}). Try again.", 503) from exc
            raise

    # Committed: the original is no longer needed.
    (backup if in_place else old_path).unlink(missing_ok=True)
    logger.info("Edited %s -> %s", song_id, new_row["path"])
    return db.get_track(settings.db_path, song_id)


def delete_track(settings: Settings, song_id: str) -> dict[str, Any]:
    """Remove the file and mark the row 'deleted' (the row is kept)."""
    library = settings.library_dir
    with db.connect(settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM v_tracks WHERE song_id = ?", (song_id,)).fetchone()
        if row is None:
            raise EditError("Track not found.", 404)
        track = dict(row)
        if track["status"] == "deleted":
            raise EditError("This track is already deleted.", 409)
        path = library / track["path"]
        _, backup = _paths(settings, song_id, track["extension"])
        moved = False
        try:
            if path.is_file():
                os.replace(path, backup)  # kept until the commit succeeds
                moved = True
            conn.execute("UPDATE tracks SET status = 'deleted', updated_at = ? WHERE song_id = ?",
                         (db.now_utc_iso(), song_id))
            conn.commit()
        except BaseException:
            conn.rollback()
            if moved:
                os.replace(backup, path)
            raise
    backup.unlink(missing_ok=True)
    logger.info("Deleted %s (%s)", song_id, track["path"])
    return db.get_track(settings.db_path, song_id)
