"""
tagwriter.py - make a track's FILE match its row in library.db.

library.db is the source of truth. Whenever a track's row changes (intake now,
the editor later), `apply_track()` brings the file in line with it:

  1. write the tags from the database into the file
  2. move/rename the file to its path (folder + "Title [song_id].ext")
  3. measure the finished file and store size_bytes, sha256 and updated_at

Tags written (the same fields apply_library.py wrote):
  title, artist, album, album artist (from the albums table), year, track,
  disc, genre, and comment (= v_tracks.comment_tag: "source_url | comment").
A field that is empty in the database is removed from the file. Embedded
cover art and any other tags are left as they are.

Several artists are stored as "A/B" in the database and written as separate
values: ID3v2.3 (MP3, WAV) keeps them as one "A/B" frame, which is how that
version stores multiple values; FLAC/Ogg/Opus get one ARTIST entry per artist.

MP3 and WAV get ID3v2.3 (best Windows Explorer / VLC compatibility) and any old
ID3v1 footer is removed. FLAC, Ogg and Opus get Vorbis comments, M4A gets MP4
atoms.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
from pathlib import Path
from typing import Any, Optional

import mutagen
from mutagen.flac import FLAC
from mutagen.id3 import COMM, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, ID3NoHeaderError
from mutagen.wave import WAVE

from app import db

logger = logging.getLogger(__name__)

TAG_FIELDS = ("title", "artist", "album", "albumartist", "year", "track", "disc", "genre", "comment")


class TagWriteError(RuntimeError):
    """The file could not be tagged, moved or measured."""


# ---------------------------------------------------------------------------
# What to write
# ---------------------------------------------------------------------------
def wanted_tags(track: dict[str, Any]) -> dict[str, Optional[str]]:
    """The tag values for a v_tracks row, as text; None = remove the tag."""
    values = {
        "title": track.get("title"),
        "artist": track.get("artist"),
        "album": track.get("album"),
        "albumartist": track.get("albumartist"),
        "year": track.get("year"),
        "track": track.get("track"),
        "disc": track.get("disc"),
        "genre": track.get("genre"),
        "comment": track.get("comment_tag"),
    }
    return {k: (str(v).strip() if v not in (None, "") and str(v).strip() else None)
            for k, v in values.items()}


def split_artists(value: str) -> list[str]:
    """'A/B' -> ['A', 'B'] (empty parts dropped)."""
    return [part.strip() for part in value.split("/") if part.strip()]


# ---------------------------------------------------------------------------
# Writers per format
# ---------------------------------------------------------------------------
def _write_id3(tags: ID3, t: dict[str, Optional[str]]) -> None:
    enc = 1  # UTF-16, valid in ID3v2.3, handles every character
    simple = {"title": TIT2, "album": TALB, "albumartist": TPE2,
              "track": TRCK, "disc": TPOS, "genre": TCON}
    for key, frame in simple.items():
        tags.delall(frame.__name__)
        if t[key]:
            tags.add(frame(encoding=enc, text=[t[key]]))
    tags.delall("TPE1")
    if t["artist"]:
        tags.add(TPE1(encoding=enc, text=split_artists(t["artist"])))
    for fid in ("TYER", "TDRC", "TDAT", "TIME", "TORY", "TDOR"):
        tags.delall(fid)
    if t["year"]:
        tags.add(TDRC(encoding=enc, text=[t["year"]]))  # saved as TYER in ID3v2.3
    tags.delall("COMM")
    if t["comment"]:
        tags.add(COMM(encoding=enc, lang="eng", desc="", text=[t["comment"]]))


def _tag_mp3(path: Path, t: dict[str, Optional[str]]) -> None:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    _write_id3(tags, t)
    tags.save(path, v1=0, v2_version=3)


def _tag_wav(path: Path, t: dict[str, Optional[str]]) -> None:
    audio = WAVE(path)
    if audio.tags is None:
        audio.add_tags()
    _write_id3(audio.tags, t)
    audio.save(v2_version=3)


VORBIS = {"title": "TITLE", "artist": "ARTIST", "album": "ALBUM", "albumartist": "ALBUMARTIST",
          "year": "DATE", "track": "TRACKNUMBER", "disc": "DISCNUMBER", "genre": "GENRE",
          "comment": "COMMENT"}


def _tag_vorbis(path: Path, t: dict[str, Optional[str]]) -> None:
    """FLAC, Ogg Vorbis and Opus all use Vorbis comments."""
    audio = FLAC(path) if path.suffix.lower() == ".flac" else mutagen.File(path)
    if audio is None:
        raise TagWriteError(f"cannot open {path.name}")
    if audio.tags is None:
        audio.add_tags()
    for key, name in VORBIS.items():
        if name in audio.tags:
            del audio.tags[name]
        if t[key]:
            audio.tags[name] = split_artists(t[key]) if key == "artist" else [t[key]]
    audio.save()


MP4_KEYS = {"title": "\xa9nam", "artist": "\xa9ART", "album": "\xa9alb", "albumartist": "aART",
            "year": "\xa9day", "genre": "\xa9gen", "comment": "\xa9cmt"}


def _tag_m4a(path: Path, t: dict[str, Optional[str]]) -> None:
    from mutagen.mp4 import MP4

    audio = MP4(path)
    if audio.tags is None:
        audio.add_tags()
    for key, atom in MP4_KEYS.items():
        audio.tags.pop(atom, None)
        if t[key]:
            audio.tags[atom] = split_artists(t[key]) if key == "artist" else [t[key]]
    for key, atom in (("track", "trkn"), ("disc", "disk")):
        audio.tags.pop(atom, None)
        if t[key] and t[key].isdigit():
            audio.tags[atom] = [(int(t[key]), 0)]
    audio.save()


WRITERS = {"mp3": _tag_mp3, "wav": _tag_wav, "flac": _tag_vorbis, "ogg": _tag_vorbis,
           "opus": _tag_vorbis, "m4a": _tag_m4a}


def write_tags(path: Path, track: dict[str, Any]) -> None:
    """Write the database's tag values into the file at `path`."""
    extension = path.suffix.lower().lstrip(".")
    writer = WRITERS.get(extension)
    if writer is None:
        raise TagWriteError(f"no tag writer for .{extension} files")
    try:
        writer(path, wanted_tags(track))
    except TagWriteError:
        raise
    except Exception as exc:
        raise TagWriteError(f"could not write tags to {path.name}: {exc}") from exc


# ---------------------------------------------------------------------------
# File facts
# ---------------------------------------------------------------------------
def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def audio_facts(path: Path) -> dict[str, Any]:
    """Duration, bitrate and whether cover art is embedded (best effort)."""
    facts: dict[str, Any] = {"duration_s": None, "bitrate_kbps": None, "has_cover_art": 0}
    try:
        audio = mutagen.File(path)
    except Exception:
        logger.warning("Could not read %s", path, exc_info=True)
        return facts
    if audio is None:
        return facts
    info = getattr(audio, "info", None)
    if info is not None:
        if getattr(info, "length", None):
            facts["duration_s"] = round(float(info.length), 3)
        if getattr(info, "bitrate", None):
            facts["bitrate_kbps"] = int(round(info.bitrate / 1000))
    tags = audio.tags
    if tags is not None:
        keys = list(tags.keys()) if hasattr(tags, "keys") else []
        if (any(str(k).startswith("APIC") for k in keys) or "covr" in keys
                or getattr(audio, "pictures", None) or "METADATA_BLOCK_PICTURE" in tags):
            facts["has_cover_art"] = 1
    return facts


# ---------------------------------------------------------------------------
# Bring one file in line with its row
# ---------------------------------------------------------------------------
def apply_track(conn: sqlite3.Connection, library_dir: Path, song_id: str, current_file: Path) -> dict[str, Any]:
    """
    Make the file match the database row of `song_id`, inside the caller's
    transaction (`conn`), and return the updated row.

    current_file: where the file is right now (its old path after an edit, or
    the scratch file during intake). The row must already hold the new values.

    Tags are written in place first, then the file is moved to its path. The
    move never overwrites a different file. If anything fails, TagWriteError is
    raised and the caller rolls back its transaction.
    """
    row = conn.execute("SELECT * FROM v_tracks WHERE song_id = ?", (song_id,)).fetchone()
    if row is None:
        raise TagWriteError(f"track {song_id} not found")
    track = dict(row)

    if not current_file.is_file():
        raise TagWriteError(f"file not found: {current_file}")
    target = library_dir / track["path"]

    write_tags(current_file, track)

    if current_file.resolve() != target.resolve():
        if target.exists():
            raise TagWriteError(f"another file already exists at {track['path']}")
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(current_file, target)  # same file system: an instant rename

    conn.execute(
        "UPDATE tracks SET size_bytes = ?, sha256 = ?, updated_at = ? WHERE song_id = ?",
        (target.stat().st_size, sha256_file(target), db.now_utc_iso(), song_id),
    )
    return dict(conn.execute("SELECT * FROM v_tracks WHERE song_id = ?", (song_id,)).fetchone())
