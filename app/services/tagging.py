"""
tagging.py - first-pass track info from yt-dlp's metadata, and cover embedding.
(Writing the database's tags into files is tagwriter.py.)

Intake stores what the site gives WITHOUT altering it:
* title:  the site's title exactly as given (no cleanup, no "Artist - Title"
          split), so nothing is lost for a later parsing or AI pass. The file
          name is built from it.
* artist: only the site's own artist field(s); several are joined with "/".
          The channel/uploader name is never used: it is often just whoever
          uploaded the video.
* year:   only the site's own release year.
Anything not given stays empty for review.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from app.services import covers

logger = logging.getLogger(__name__)


@dataclass
class TrackMetadata:
    """First-pass information about one track, as the site gave it."""

    title: str
    artist: Optional[str]
    album: Optional[str]      # the site's album field; kept in notes only
    year: Optional[str]


def _text(value: Any) -> str:
    """Return a stripped string, or "" if the value is missing/not text."""
    return value.strip() if isinstance(value, str) else ""


def build_metadata(info: dict[str, Any]) -> TrackMetadata:
    """First-pass metadata from a yt-dlp `info` dict, taken as given (see above)."""
    artists = info.get("artists")
    if isinstance(artists, list) and artists and all(isinstance(a, str) for a in artists):
        artist = "/".join(a.strip() for a in artists if a.strip())
    else:
        artist = _text(info.get("artist"))

    # The title as given. Only control characters (tabs, line breaks), which
    # cannot appear in a file name, become spaces.
    raw_title = info.get("title") if isinstance(info.get("title"), str) else ""
    title = re.sub(r"[\x00-\x1f]", " ", raw_title).strip() or _text(info.get("id")) or "Untitled"

    release_year = info.get("release_year")
    year = str(release_year) if isinstance(release_year, int) and 1000 <= release_year <= 9999 else None

    return TrackMetadata(
        title=title,
        artist=artist or None,
        album=_text(info.get("album")) or None,
        year=year,
    )


# ---------------------------------------------------------------------------
# Cover art
# ---------------------------------------------------------------------------
def embed_cover(path: Path, cover_path: Optional[Path]) -> None:
    """
    Embed the downloaded thumbnail (already converted to JPEG by yt-dlp) as the
    front cover. Works for every format covers.py supports.
    Problems are logged, never raised: a missing cover must not lose a download.
    """
    if not cover_path or not cover_path.is_file():
        return
    try:
        covers.write_cover(path, cover_path.read_bytes())
    except Exception:
        logger.warning("Could not embed cover art in %s", path, exc_info=True)
