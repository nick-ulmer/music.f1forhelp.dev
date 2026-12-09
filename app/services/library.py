"""
library.py - safe lookup of files inside the library folder.

Every stored path is relative to the library folder and uses forward slashes,
e.g. "Game/Indie/Rain World/Ancient [0231].mp3" (v_tracks.path).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional


def resolve_library_file(library_dir: Path, relative_path: str) -> Optional[Path]:
    """
    Turn a stored relative path back into a real file path, but ONLY if the
    result is a file inside the library folder.

    The stored paths come from our own database, so this should always hold; the
    check is a cheap guard against path traversal ("../") if a row is ever
    edited by hand or corrupted.
    """
    root = library_dir.resolve()
    candidate = (root / relative_path).resolve()
    if candidate.is_file() and candidate.is_relative_to(root):
        return candidate
    return None
