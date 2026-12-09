"""
db.py - SQLite access to the library database (library.db).

Design notes
------------
* library.db sits at the base of the library folder and is the source of
  truth. Tags, file locations and playlist files are written FROM it.
* The server never creates or rebuilds the database. At startup it checks that
  library.db exists and has the schema version this code was written for
  (PRAGMA user_version), and refuses to start otherwise. That way a wrong
  LIBRARY_DIR can never produce an empty new library by accident.
* Plain `sqlite3` from the standard library, no ORM. Every query is visible SQL.
* One short-lived connection per operation (`with connect(path) as conn`).
* The journal mode is left as it is in the file (the default rollback journal).
  WAL needs shared memory, which is unreliable on Docker Desktop bind mounts.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

# The schema version (PRAGMA user_version) this code expects.
SCHEMA_VERSION = 2

# Track statuses (tracks.status).
STATUSES = ("intake", "active", "archived", "deleted")

# Special folder filter value: every folder except _ARCHIVE and its subfolders.
NO_ARCHIVE = "(no-archive)"

# Sort choices for list_tracks: name -> ORDER BY clause (path breaks ties).
SORTS = {
    "path": "path COLLATE NOCASE",
    "added": "added_at DESC, path COLLATE NOCASE",
    "updated": "updated_at DESC, path COLLATE NOCASE",
    "title": "title COLLATE NOCASE, path COLLATE NOCASE",
    "artist": "artist IS NULL, artist COLLATE NOCASE, title COLLATE NOCASE",
    "album": "album IS NULL, album COLLATE NOCASE, track, title COLLATE NOCASE",
    "folder": "folder COLLATE NOCASE, title COLLATE NOCASE",
    "length": "duration_s IS NULL, duration_s DESC, path COLLATE NOCASE",
}


class DatabaseError(RuntimeError):
    """Raised at startup when library.db is missing or has the wrong version."""


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    """
    Open a connection, commit on success, roll back on error, always close.

    `row_factory = sqlite3.Row` makes rows behave like dicts (row["title"]).
    """
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    # Wait up to 30s instead of failing instantly if another writer is active
    # (for example DB Browser with unsaved changes).
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def check_db(db_path: Path) -> None:
    """Make sure library.db exists and has the expected schema version."""
    if not db_path.is_file():
        raise DatabaseError(
            f"{db_path} not found. Put library.db at the base of the library folder "
            "and check LIBRARY_DIR in .env."
        )
    with connect(db_path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        raise DatabaseError(
            f"{db_path} has schema version {version}; this server needs version {SCHEMA_VERSION}."
        )


def now_utc_iso() -> str:
    """Current time as an ISO 8601 UTC string, e.g. 2026-12-02T16:30:00+00:00."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


# ---------------------------------------------------------------------------
# Tracks
# ---------------------------------------------------------------------------
# A track is a row of v_tracks: the tracks table plus filename, path,
# albumartist, top_folder, folder_sync and comment_tag.

def _track_filters(
    search: Optional[str],
    folder: Optional[str],
    status: Optional[str],
    genre: Optional[str],
    album: Optional[str],
    ids: Optional[list[str]],
) -> tuple[list[str], list[Any]]:
    """Build the WHERE clauses shared by list_tracks and the zip download."""
    where: list[str] = []
    params: list[Any] = []

    if search:
        # Escape LIKE wildcards in the user's text so "100%" searches literally.
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        fields = ("title", "artist", "album", "folder", "song_id")
        where.append("(" + " OR ".join(f"{f} LIKE ? ESCAPE '\\'" for f in fields) + ")")
        params.extend([pattern] * len(fields))

    if folder == NO_ARCHIVE:
        # Everything except _ARCHIVE and its subfolders.
        where.append("folder <> '_ARCHIVE' AND substr(folder, 1, 9) <> '_ARCHIVE/'")
    elif folder:
        # The folder itself and everything below it.
        where.append("(folder = ? OR substr(folder, 1, ?) = ?)")
        params.extend([folder, len(folder) + 1, folder + "/"])

    if status == "all":
        pass
    elif status:
        where.append("status = ?")
        params.append(status)
    else:
        where.append("status <> 'deleted'")  # default: everything still on disk

    if genre == "(none)":
        where.append("genre IS NULL")
    elif genre:
        where.append("genre = ?")
        params.append(genre)

    if album == "(none)":
        where.append("album IS NULL")
    elif album:
        where.append("album = ?")
        params.append(album)

    if ids is not None:
        if not ids:
            where.append("0")
        else:
            where.append(f"song_id IN ({', '.join('?' for _ in ids)})")
            params.extend(ids)

    return where, params


def list_tracks(
    db_path: Path,
    search: Optional[str] = None,
    folder: Optional[str] = None,
    status: Optional[str] = None,
    genre: Optional[str] = None,
    album: Optional[str] = None,
    ids: Optional[list[str]] = None,
    sort: str = "path",
) -> list[dict[str, Any]]:
    """
    List tracks from v_tracks.

    search: text matched against title, artist, album, folder and song ID
    folder: a folder path; includes its subfolders. NO_ARCHIVE = all but _ARCHIVE
    status: one of STATUSES, "all", or None (= everything except deleted)
    genre / album: exact name, or "(none)" for tracks without one
    ids:    restrict to these song IDs
    sort:   a key of SORTS (path, added and updated newest first, ...)
    """
    where, params = _track_filters(search, folder, status, genre, album, ids)
    sql = "SELECT * FROM v_tracks"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY " + SORTS.get(sort, SORTS["path"])
    with connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_track(db_path: Path, song_id: str) -> Optional[dict[str, Any]]:
    """Return one track (from v_tracks) as a dict, or None."""
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM v_tracks WHERE song_id = ?", (song_id,)).fetchone()
    return _row_to_dict(row) if row else None


# ---------------------------------------------------------------------------
# Folders, genres, albums (for the filters and, later, the editor)
# ---------------------------------------------------------------------------
def list_folders(db_path: Path) -> list[dict[str, Any]]:
    """
    Every folder with its settings and track counts (tracks not deleted).
    direct = tracks in the folder itself, total = including subfolders.
    """
    sql = """
        SELECT f.*,
               (SELECT COUNT(*) FROM tracks t
                 WHERE t.status <> 'deleted' AND t.folder = f.path) AS direct,
               (SELECT COUNT(*) FROM tracks t
                 WHERE t.status <> 'deleted'
                   AND (t.folder = f.path
                        OR substr(t.folder, 1, length(f.path) + 1) = f.path || '/')) AS total
        FROM folders f
        ORDER BY f.path COLLATE NOCASE
    """
    with connect(db_path) as conn:
        return [_row_to_dict(r) for r in conn.execute(sql).fetchall()]


def list_genres(db_path: Path) -> list[dict[str, Any]]:
    """Every genre with its track count (tracks not deleted)."""
    sql = """
        SELECT g.*, (SELECT COUNT(*) FROM tracks t
                      WHERE t.status <> 'deleted' AND t.genre = g.name) AS tracks
        FROM genres g ORDER BY g.name
    """
    with connect(db_path) as conn:
        return [_row_to_dict(r) for r in conn.execute(sql).fetchall()]


def list_albums(db_path: Path) -> list[dict[str, Any]]:
    """Every album with its track count (tracks not deleted)."""
    sql = """
        SELECT a.*, (SELECT COUNT(*) FROM tracks t
                      WHERE t.status <> 'deleted' AND t.album = a.name) AS tracks
        FROM albums a ORDER BY a.name COLLATE NOCASE
    """
    with connect(db_path) as conn:
        return [_row_to_dict(r) for r in conn.execute(sql).fetchall()]


# ---------------------------------------------------------------------------
# Whole-database export
# ---------------------------------------------------------------------------
def backup_to(db_path: Path, destination: Path) -> None:
    """
    Write a consistent copy of the database to `destination`, using SQLite's
    backup API, without stopping the server.
    """
    source = sqlite3.connect(db_path, timeout=30)
    target = sqlite3.connect(destination)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
