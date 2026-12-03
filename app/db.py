"""
db.py - SQLite access for the track library.

Design notes
------------
* Plain `sqlite3` from the standard library, no ORM. Every query is visible SQL.
* One short-lived connection per operation (`with connect(path) as conn`). That
  is simple and thread-safe: the web request threads and the background download
  worker never share a connection object.
* WAL journal mode lets the web page read the track list while the worker is
  writing a new track.
* The schema version is stored in SQLite's built-in `PRAGMA user_version`.
  To change the schema later, add a migration step to `MIGRATIONS` and bump the
  list; `init_db` applies any step the database has not seen yet.
* The embedded tags in the audio files remain the source of truth for what
  players display. This table is an index that can be rebuilt by rescanning.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

# ---------------------------------------------------------------------------
# Schema and migrations
# ---------------------------------------------------------------------------
# MIGRATIONS[i] upgrades a database from version i to version i+1.
MIGRATIONS: list[str] = [
    # --- version 0 -> 1: the first (and so far only) table ------------------
    """
    CREATE TABLE tracks (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        -- Path of the audio file relative to the music folder, always with
        -- forward slashes, e.g. "Some Artist/Some Title.mp3".
        file_path        TEXT    NOT NULL UNIQUE,
        title            TEXT    NOT NULL,
        artist           TEXT    NOT NULL,
        album            TEXT,
        duration_seconds INTEGER,
        format           TEXT    NOT NULL,   -- file extension without the dot
        size_bytes       INTEGER NOT NULL,
        sha256           TEXT    NOT NULL,   -- hash of the final file bytes
        source_url       TEXT,               -- the URL the user pasted
        source_site      TEXT,               -- yt-dlp extractor name, e.g. "Youtube"
        source_id        TEXT,               -- the site's own id for the item
        added_at         TEXT    NOT NULL    -- ISO 8601 UTC timestamp
    );

    -- The same item from the same site cannot be added twice. This is what
    -- powers the "already in library" duplicate check.
    CREATE UNIQUE INDEX idx_tracks_source
        ON tracks (source_site, source_id)
        WHERE source_id IS NOT NULL;

    CREATE INDEX idx_tracks_artist_title ON tracks (artist, title);
    """,
]

SCHEMA_VERSION = len(MIGRATIONS)


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    """
    Open a connection, commit on success, roll back on error, always close.

    `row_factory = sqlite3.Row` makes rows behave like dicts (row["title"]).
    """
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    # Wait up to 30s instead of failing instantly if another writer is active.
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path) -> None:
    """Create the database file and apply any migrations it has not had yet."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as conn:
        # WAL mode is stored in the database file, so setting it once is enough.
        conn.execute("PRAGMA journal_mode = WAL")
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        for version in range(current, SCHEMA_VERSION):
            conn.executescript(MIGRATIONS[version])
            # PRAGMA does not accept bound parameters, so format the int in.
            conn.execute(f"PRAGMA user_version = {version + 1}")


# ---------------------------------------------------------------------------
# Track queries
# ---------------------------------------------------------------------------
def now_utc_iso() -> str:
    """Current time as an ISO 8601 UTC string, e.g. 2026-12-02T16:30:00+00:00."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def insert_track(db_path: Path, **fields: Any) -> int:
    """
    Insert one track and return its new id.

    `fields` must use the column names of the tracks table. `added_at` is filled
    in automatically when not supplied.
    """
    fields.setdefault("added_at", now_utc_iso())
    columns = ", ".join(fields)
    placeholders = ", ".join("?" for _ in fields)
    with connect(db_path) as conn:
        cursor = conn.execute(
            f"INSERT INTO tracks ({columns}) VALUES ({placeholders})",
            list(fields.values()),
        )
        return int(cursor.lastrowid)


def get_track(db_path: Path, track_id: int) -> Optional[dict[str, Any]]:
    """Return one track as a dict, or None if the id does not exist."""
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    return _row_to_dict(row) if row else None


def find_by_source(db_path: Path, source_site: str, source_id: str) -> Optional[dict[str, Any]]:
    """Find a track by the site + id it was downloaded from (duplicate check)."""
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM tracks WHERE source_site = ? AND source_id = ?",
            (source_site, source_id),
        ).fetchone()
    return _row_to_dict(row) if row else None


def list_tracks(
    db_path: Path,
    search: Optional[str] = None,
    ids: Optional[list[int]] = None,
) -> list[dict[str, Any]]:
    """
    List tracks, newest first.

    search: optional text; matches against title, artist and album.
    ids:    optional list of track ids to restrict the result to.
    """
    where: list[str] = []
    params: list[Any] = []

    if search:
        # Escape LIKE wildcards in the user's text so "100%" searches literally.
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        where.append(
            "(title LIKE ? ESCAPE '\\' OR artist LIKE ? ESCAPE '\\' OR album LIKE ? ESCAPE '\\')"
        )
        params.extend([pattern, pattern, pattern])

    if ids is not None:
        if not ids:
            return []
        where.append(f"id IN ({', '.join('?' for _ in ids)})")
        params.extend(ids)

    sql = "SELECT * FROM tracks"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY added_at DESC, id DESC"

    with connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(row) for row in rows]


def delete_track(db_path: Path, track_id: int) -> bool:
    """Delete the database row. Returns True if a row existed."""
    with connect(db_path) as conn:
        cursor = conn.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
        return cursor.rowcount > 0


def backup_to(db_path: Path, destination: Path) -> None:
    """
    Write a consistent copy of the database to `destination`.

    The live database runs in WAL mode, so copying the file directly while the
    server is running could miss recent changes. SQLite's backup API takes a
    proper snapshot instead, without stopping the server.
    """
    source = sqlite3.connect(db_path)
    target = sqlite3.connect(destination)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


# Every column of the tracks table, in order (used for the CSV export header).
TRACK_COLUMNS = [
    "id", "file_path", "title", "artist", "album", "duration_seconds", "format",
    "size_bytes", "sha256", "source_url", "source_site", "source_id", "added_at",
]
