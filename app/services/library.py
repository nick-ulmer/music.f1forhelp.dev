"""
library.py - everything about files on disk: safe names, final placement,
hashing, and safe lookup.

Folder layout (first pass):

    <music_dir>/<Artist>/<Title>.<ext>

Names are sanitized when the file is created. Besides the characters that are
illegal on Windows, we also remove '#', '%' and '?': VLC parses playlist paths
like URIs, and those three characters break relative playlist entries.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Optional

# Characters removed from file and folder names:
#   < > : " / \ | ? *   -> illegal on Windows (and / is the path separator)
#   # %                 -> break URI-style playlist parsing in VLC
#   control characters  -> never wanted in a name
_UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*#%\x00-\x1f]')

# Names Windows refuses to create (a bind-mounted folder lives on Windows).
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_name(text: str, fallback: str, max_length: int = 120) -> str:
    """
    Turn arbitrary text into a safe single path component.

    - removes unsafe characters (see above)
    - collapses runs of whitespace to one space
    - strips leading/trailing spaces and dots (Windows dislikes trailing dots)
    - truncates very long names
    - returns `fallback` if nothing usable is left
    """
    cleaned = _UNSAFE_CHARS.sub("", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    cleaned = cleaned[:max_length].strip(" .")
    if not cleaned:
        return fallback
    if cleaned.upper() in _WINDOWS_RESERVED:
        cleaned += "_"
    return cleaned


def unique_path(directory: Path, stem: str, extension: str) -> Path:
    """
    Return a path in `directory` that does not exist yet.

    "Song.mp3" is used if free, otherwise "Song (2).mp3", "Song (3).mp3", ...
    """
    candidate = directory / f"{stem}.{extension}"
    counter = 2
    while candidate.exists():
        candidate = directory / f"{stem} ({counter}).{extension}"
        counter += 1
    return candidate


def destination_for(music_dir: Path, artist: str, title: str, extension: str) -> Path:
    """Work out (and create the folder for) the final path of a new track."""
    artist_dir = music_dir / safe_name(artist, "Unknown Artist")
    artist_dir.mkdir(parents=True, exist_ok=True)
    return unique_path(artist_dir, safe_name(title, "Untitled"), extension.lower())


def relative_posix(path: Path, music_dir: Path) -> str:
    """Path relative to the music folder, with forward slashes (stored in the DB)."""
    return path.relative_to(music_dir).as_posix()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """SHA-256 of a file, read in chunks so large files do not fill memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_library_file(music_dir: Path, relative_path: str) -> Optional[Path]:
    """
    Turn a stored relative path back into a real file path, but ONLY if the
    result is a file inside the music folder.

    The stored paths come from our own database, so this should always hold; the
    check is a cheap guard against path traversal ("../") if a row is ever
    edited by hand or corrupted.
    """
    root = music_dir.resolve()
    candidate = (root / relative_path).resolve()
    if candidate.is_file() and candidate.is_relative_to(root):
        return candidate
    return None


def remove_empty_parents(path: Path, music_dir: Path) -> None:
    """After deleting a file, remove its artist folder if it is now empty."""
    root = music_dir.resolve()
    parent = path.resolve().parent
    # Never remove the music folder itself, and stop at the first non-empty folder.
    while parent != root and parent.is_relative_to(root):
        try:
            parent.rmdir()  # only succeeds when the folder is empty
        except OSError:
            break
        parent = parent.parent
