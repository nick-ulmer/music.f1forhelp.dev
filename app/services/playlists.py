"""
playlists.py - playlists in library.db and their .m3u8 files in _PLAYLISTS/.

Two kinds (see the views in library.db):

* Folder playlists: generated from a folder (subfolders included, active
  tracks only) when that folder's `playlist` flag is 1. Never edited by hand.
  File: _PLAYLISTS/Folders/<folder path with " - ">.m3u8
* Manual playlists: the playlists + playlist_tracks tables. Permanent id,
  name, status active/archived (no permanent delete), sync flag.
  File: _PLAYLISTS/<name>.m3u8, or _PLAYLISTS/_ARCHIVE/<name>.m3u8 when archived.

Rules (decided 2026-12-09):
* Only active tracks can be added to a playlist. The same track may appear
  more than once.
* A track that is later archived, deleted or moved back to _INTAKE stays in
  the playlist in the database, but is left out of the file.
* Files are plain lists of relative paths (UTF-8, one per line, no #EXTM3U or
  #EXTINF lines), e.g. "../Electronic/_Misc/Title [05ce].mp3", so they keep
  working when the library folder is copied elsewhere (a phone).
* The server owns _PLAYLISTS/: write_all() rewrites only files whose content
  changed and removes .m3u8 files there that no playlist produces any more
  (after a rename, archive, or a folder's flag turned off). Other files are
  left alone.

write_all() runs at startup and after every change that can affect a file:
an edit, a delete, any playlist change, a folder flag change.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from app import db

logger = logging.getLogger(__name__)

PLAYLISTS_DIR = "_PLAYLISTS"
# Characters Windows forbids in file names; not allowed in playlist names.
FORBIDDEN = set('\\/:*?"<>|')

_write_lock = threading.Lock()


class PlaylistError(Exception):
    """A user-facing problem with a playlist change. `status` = HTTP status."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
def _relative(playlist_file: str, track_path: str) -> str:
    """Path of a track as seen from the folder the playlist file is in."""
    depth = len(PurePosixPath(playlist_file).parent.parts)
    return "../" * depth + track_path


def _content(playlist_file: str, track_paths: list[str]) -> str:
    return "".join(_relative(playlist_file, p) + "\n" for p in track_paths)


def wanted_files(conn: sqlite3.Connection) -> dict[str, str]:
    """Every playlist file the database calls for: {relative file path: content}."""
    files: dict[str, str] = {}

    folder_tracks: dict[str, list[str]] = {}
    for row in conn.execute(
            "SELECT folder, path FROM v_folder_playlist_tracks ORDER BY folder, position"):
        folder_tracks.setdefault(row["folder"], []).append(row["path"])
    for row in conn.execute("SELECT folder, file FROM v_folder_playlists"):
        files[row["file"]] = _content(row["file"], folder_tracks.get(row["folder"], []))

    manual_tracks: dict[int, list[str]] = {}
    for row in conn.execute(
            """SELECT pt.playlist_id, t.path FROM playlist_tracks pt
               JOIN v_tracks t ON t.song_id = pt.song_id AND t.status = 'active'
               ORDER BY pt.playlist_id, pt.position"""):
        manual_tracks.setdefault(row["playlist_id"], []).append(row["path"])
    for row in conn.execute("SELECT id, file FROM v_playlists"):
        files[row["file"]] = _content(row["file"], manual_tracks.get(row["id"], []))
    return files


def write_all(library_dir: Path, db_path: Path) -> dict[str, int]:
    """
    Bring _PLAYLISTS/ in line with the database. Returns counts of files
    written, removed and left unchanged. Never raises: problems are logged,
    because a playlist file must not undo or block the change that caused it.
    """
    counts = {"written": 0, "removed": 0, "unchanged": 0}
    try:
        with _write_lock:
            with db.connect(db_path) as conn:
                wanted = wanted_files(conn)
            root = library_dir / PLAYLISTS_DIR
            root.mkdir(exist_ok=True)

            for relative, content in wanted.items():
                target = library_dir / relative
                data = content.encode("utf-8")
                if target.is_file() and target.read_bytes() == data:
                    counts["unchanged"] += 1
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                temp = target.with_name(target.name + ".tmp")
                temp.write_bytes(data)
                os.replace(temp, target)  # never a half-written playlist
                counts["written"] += 1

            keep = {os.path.normcase(str(library_dir / r)) for r in wanted}
            for existing in root.rglob("*.m3u8"):
                if os.path.normcase(str(existing)) not in keep:
                    existing.unlink(missing_ok=True)
                    counts["removed"] += 1
    except Exception:
        logger.exception("Could not write the playlist files")
        return counts
    if counts["written"] or counts["removed"]:
        logger.info("Playlists: %(written)d written, %(removed)d removed", counts)
    return counts


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def list_playlists(db_path: Path) -> list[dict[str, Any]]:
    with db.connect(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM v_playlists ORDER BY status, name COLLATE NOCASE")]


def get_playlist(db_path: Path, playlist_id: int) -> dict[str, Any]:
    """One playlist with its entries in order (each with the track's details)."""
    with db.connect(db_path) as conn:
        row = conn.execute("SELECT * FROM v_playlists WHERE id = ?", (playlist_id,)).fetchone()
        if row is None:
            raise PlaylistError("Playlist not found.", 404)
        entries = [dict(r) for r in conn.execute(
            """SELECT pt.position, t.song_id, t.title, t.artist, t.album, t.genre, t.folder,
                      t.status, t.duration_s, t.path
               FROM playlist_tracks pt JOIN v_tracks t ON t.song_id = pt.song_id
               WHERE pt.playlist_id = ? ORDER BY pt.position""", (playlist_id,))]
    playlist = dict(row)
    for entry in entries:
        entry["in_file"] = entry["status"] == "active"
    playlist["entries"] = entries
    return playlist


def folder_playlists(db_path: Path) -> list[dict[str, Any]]:
    """Every folder that can have a generated playlist, with its flag."""
    sql = """
        SELECT f.path AS folder, f.kind, f.depth, f.playlist, f.sync,
               '_PLAYLISTS/Folders/' || REPLACE(f.path, '/', ' - ') || '.m3u8' AS file,
               (SELECT COUNT(*) FROM tracks t WHERE t.status = 'active'
                  AND (t.folder = f.path OR substr(t.folder, 1, length(f.path) + 1) = f.path || '/'))
                 AS tracks
        FROM folders f
        WHERE f.kind NOT IN ('archive', 'intake')
        ORDER BY f.path COLLATE NOCASE
    """
    with db.connect(db_path) as conn:
        return [dict(r) for r in conn.execute(sql)]


# ---------------------------------------------------------------------------
# Changing
# ---------------------------------------------------------------------------
def _check_name(conn: sqlite3.Connection, name: Optional[str], own_id: Optional[int]) -> str:
    name = (name or "").strip()
    if not name:
        raise PlaylistError("Enter a name.")
    if len(name) > 150:
        raise PlaylistError("The name is too long (150 characters at most).")
    bad = sorted(set(name) & FORBIDDEN)
    if bad or any(ord(c) < 32 for c in name):
        raise PlaylistError("The name cannot contain " + " ".join(bad or ["control characters"]) + ".")
    if name.startswith(".") or name.endswith("."):
        raise PlaylistError("The name cannot start or end with a dot.")
    # Case-insensitive, because Windows file names are.
    clash = conn.execute("SELECT id FROM playlists WHERE name = ? COLLATE NOCASE AND id IS NOT ?",
                         (name, own_id)).fetchone()
    if clash:
        raise PlaylistError(f"A playlist named {name!r} already exists.", 409)
    return name


def create_playlist(db_path: Path, name: str, notes: Optional[str] = None) -> int:
    now = db.now_utc_iso()
    with db.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        name = _check_name(conn, name, None)
        cursor = conn.execute(
            "INSERT INTO playlists (name, status, sync, created_at, updated_at, notes) "
            "VALUES (?, 'active', 1, ?, ?, ?)", (name, now, now, (notes or "").strip() or None))
        return int(cursor.lastrowid)


def update_playlist(db_path: Path, playlist_id: int, name: Optional[str] = None,
                    status: Optional[str] = None, sync: Optional[bool] = None,
                    notes: Optional[str] = None) -> None:
    """Change any of name, status (active/archived), sync, notes. None = keep."""
    with db.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
        if row is None:
            raise PlaylistError("Playlist not found.", 404)
        values = dict(row)
        if name is not None:
            values["name"] = _check_name(conn, name, playlist_id)
        if status is not None:
            if status not in ("active", "archived"):
                raise PlaylistError("Status must be active or archived.")
            values["status"] = status
        if sync is not None:
            values["sync"] = 1 if sync else 0
        if notes is not None:
            values["notes"] = notes.strip() or None
        conn.execute(
            "UPDATE playlists SET name = ?, status = ?, sync = ?, notes = ?, updated_at = ? WHERE id = ?",
            (values["name"], values["status"], values["sync"], values["notes"], db.now_utc_iso(),
             playlist_id))


def set_tracks(db_path: Path, playlist_id: int, song_ids: list[str], append: bool = False) -> None:
    """
    Replace the playlist's entries with `song_ids` in that order, or add them
    at the end (append=True). A track not already in the playlist must be
    active; tracks already in it may stay whatever their status.
    """
    with db.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM playlists WHERE id = ?", (playlist_id,)).fetchone() is None:
            raise PlaylistError("Playlist not found.", 404)
        current = [r[0] for r in conn.execute(
            "SELECT song_id FROM playlist_tracks WHERE playlist_id = ? ORDER BY position",
            (playlist_id,))]
        new_list = current + list(song_ids) if append else list(song_ids)

        already = set(current) if not append else set()
        statuses = {r[0]: r[1] for r in conn.execute(
            f"SELECT song_id, status FROM tracks WHERE song_id IN ({','.join('?' * len(set(new_list)))})",
            list(set(new_list)))} if new_list else {}
        for song_id in (song_ids if append else new_list):
            if song_id not in statuses:
                raise PlaylistError(f"Track {song_id} does not exist.")
            if song_id not in already and statuses[song_id] != "active":
                raise PlaylistError(
                    f"Track {song_id} is {statuses[song_id]}; only active tracks can be added.")

        conn.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,))
        conn.executemany(
            "INSERT INTO playlist_tracks (playlist_id, position, song_id) VALUES (?, ?, ?)",
            [(playlist_id, i, sid) for i, sid in enumerate(new_list, start=1)])
        conn.execute("UPDATE playlists SET updated_at = ? WHERE id = ?", (db.now_utc_iso(), playlist_id))


def set_folder_flag(db_path: Path, folder: str, on: bool) -> None:
    """Turn a folder's generated playlist on or off (folders.playlist)."""
    with db.connect(db_path) as conn:
        row = conn.execute("SELECT kind FROM folders WHERE path = ?", (folder,)).fetchone()
        if row is None:
            raise PlaylistError("Folder not found.", 404)
        if row["kind"] in ("archive", "intake"):
            raise PlaylistError("_ARCHIVE and _INTAKE folders have no playlists.")
        conn.execute("UPDATE folders SET playlist = ? WHERE path = ?", (1 if on else 0, folder))
