"""
tagging.py - turn yt-dlp's raw metadata into clean track info, and write tags
into the audio file.

Why this module exists
----------------------
YouTube metadata is messy: titles like "Artist - Song (Official Video) [HD]",
channel names like "Artist - Topic". This module applies a LIGHT, predictable
cleanup. It is deliberately simple; deeper cleanup (MusicBrainz lookups, manual
editing) is planned as a separate action, not part of the first-pass intake.

Tag policy
----------
* MP3: ID3v2.3 (the most widely understood version; some Android players and
  media scanners mishandle v2.4). Text is written as UTF-16, which v2.3 allows,
  so accented and non-Latin characters survive. Cover art is embedded, and the
  source URL is stored in a custom text frame named SOURCE_URL.
* Other formats (m4a, opus, flac): title, artist and album are set through
  mutagen's "easy" interface. Cover art and the source URL are not embedded
  for these yet; the database still records the URL.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import mutagen
from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, TPE2, TXXX, Encoding, ID3NoHeaderError

logger = logging.getLogger(__name__)

UNKNOWN_ARTIST = "Unknown Artist"

# Bracketed noise at the end of titles, e.g. "(Official Video)", "[HD]",
# "(Official Lyric Video)", "(Lyrics)". Only the bracketed forms are removed so
# real title words are never touched.
_NOISE_IN_BRACKETS = re.compile(
    r"\s*[\(\[]\s*"
    r"(?:(?:official\s+)?(?:music\s+video|lyric\s+video|video|audio|lyrics?|visuali[sz]er)"
    r"|hd|hq|4k)"
    r"\s*[\)\]]",
    re.IGNORECASE,
)


@dataclass
class TrackMetadata:
    """Clean, ready-to-store information about one track."""

    title: str
    artist: str
    album: Optional[str]
    duration_seconds: Optional[int]


def _text(value: Any) -> str:
    """Return a stripped string, or "" if the value is missing/not text."""
    return value.strip() if isinstance(value, str) else ""


def clean_title(title: str) -> str:
    """Remove bracketed noise such as "(Official Video)" and tidy whitespace."""
    cleaned = _NOISE_IN_BRACKETS.sub("", title)
    return re.sub(r"\s+", " ", cleaned).strip()


def _clean_channel(name: str) -> str:
    """YouTube auto-generated artist channels end in " - Topic"; drop that."""
    return re.sub(r"\s+-\s+Topic$", "", name, flags=re.IGNORECASE).strip()


def build_metadata(info: dict[str, Any]) -> TrackMetadata:
    """
    Build clean metadata from a yt-dlp `info` dict.

    Artist, in order of preference:
      1. the explicit "artist" field (present for YouTube Music style uploads)
      2. an "Artist - Title" pattern in the video title
      3. the channel/uploader name (without " - Topic")
      4. "Unknown Artist"

    The "Artist - Title" split is a heuristic and can be wrong for titles that
    contain " - " for other reasons; a later organization step can fix those.
    """
    explicit_artist = _text(info.get("artist"))
    if not explicit_artist:
        artists = info.get("artists")
        if isinstance(artists, list) and artists and isinstance(artists[0], str):
            explicit_artist = artists[0].strip()

    title = _text(info.get("track")) or _text(info.get("title"))
    artist = explicit_artist

    if artist:
        # "Artist - Title" where the artist is already known: drop the prefix.
        prefix = f"{artist} - "
        if title.lower().startswith(prefix.lower()):
            title = title[len(prefix):]
    elif " - " in title:
        left, right = title.split(" - ", 1)
        if left.strip() and right.strip():
            artist, title = left.strip(), right.strip()

    if not artist:
        artist = _clean_channel(_text(info.get("channel")) or _text(info.get("uploader")))

    title = clean_title(title) or _text(info.get("id")) or "Untitled"
    artist = artist or UNKNOWN_ARTIST

    duration = info.get("duration")
    return TrackMetadata(
        title=title,
        artist=artist,
        album=_text(info.get("album")) or None,
        duration_seconds=int(duration) if isinstance(duration, (int, float)) else None,
    )


def read_duration(path: Path) -> Optional[int]:
    """Real duration of the finished audio file in whole seconds, if readable."""
    try:
        audio = mutagen.File(path)
        if audio is not None and audio.info is not None:
            return int(round(audio.info.length))
    except Exception:  # unreadable file: caller falls back to yt-dlp's number
        logger.warning("Could not read duration from %s", path, exc_info=True)
    return None


# ---------------------------------------------------------------------------
# Writing tags
# ---------------------------------------------------------------------------
def write_tags(
    path: Path,
    meta: TrackMetadata,
    cover_path: Optional[Path] = None,
    source_url: Optional[str] = None,
) -> None:
    """Write tags into the audio file, choosing the method by file extension."""
    if path.suffix.lower() == ".mp3":
        _write_mp3_tags(path, meta, cover_path, source_url)
    else:
        _write_easy_tags(path, meta)


def _write_mp3_tags(
    path: Path,
    meta: TrackMetadata,
    cover_path: Optional[Path],
    source_url: Optional[str],
) -> None:
    """Full ID3v2.3 tagging for MP3 files."""
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    # setall() replaces any existing frames of that kind (for example the ones
    # yt-dlp's own metadata step wrote), so we never end up with duplicates.
    # Encoding.UTF16 is valid in ID3v2.3 and handles every character.
    enc = Encoding.UTF16
    tags.setall("TIT2", [TIT2(encoding=enc, text=[meta.title])])
    tags.setall("TPE1", [TPE1(encoding=enc, text=[meta.artist])])
    # Album artist makes players group an album under one artist even when
    # individual tracks list guests.
    tags.setall("TPE2", [TPE2(encoding=enc, text=[meta.artist])])
    if meta.album:
        tags.setall("TALB", [TALB(encoding=enc, text=[meta.album])])

    if source_url:
        # Custom text frame. Players ignore it; our own server can read it.
        tags.delall("TXXX:SOURCE_URL")
        tags.add(TXXX(encoding=enc, desc="SOURCE_URL", text=[source_url]))

    if cover_path and cover_path.is_file():
        mime = "image/png" if cover_path.suffix.lower() == ".png" else "image/jpeg"
        tags.delall("APIC")
        tags.add(
            APIC(
                encoding=enc,
                mime=mime,
                type=3,  # 3 = "front cover"
                desc="Cover",
                data=cover_path.read_bytes(),
            )
        )

    # v2_version=3 -> write ID3v2.3; v1=0 -> do not add an old ID3v1 footer.
    tags.save(path, v2_version=3, v1=0)


def _write_easy_tags(path: Path, meta: TrackMetadata) -> None:
    """Best-effort title/artist/album tagging for m4a, opus, flac and similar."""
    try:
        audio = mutagen.File(path, easy=True)
        if audio is None:
            logger.warning("mutagen could not open %s; leaving tags as they are", path)
            return
        if audio.tags is None:
            audio.add_tags()
        audio["title"] = [meta.title]
        audio["artist"] = [meta.artist]
        audio["albumartist"] = [meta.artist]
        if meta.album:
            audio["album"] = [meta.album]
        audio.save()
    except Exception:
        # Tagging problems should not lose a successful download.
        logger.warning("Could not write tags to %s", path, exc_info=True)
