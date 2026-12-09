"""
ytdlp.py - the only module that talks to yt-dlp.

It uses yt-dlp as a Python library (not by launching a subprocess), which gives
us progress callbacks and the metadata dict directly.

One call handles a single track OR a whole playlist, because yt-dlp expands
playlists by itself. For every finished item yt-dlp has already:
  1. extracted its info
  2. downloaded the best audio
  3. converted it to the configured format with ffmpeg (FFmpegExtractAudio)
  4. downloaded and converted the thumbnail to JPEG (used as cover art)
There is no duplicate check: the same item can be added more than once.
and then calls `on_item` so the rest of the app can tag, file and record it
right away, before yt-dlp moves on to the next playlist item.

A problem with one playlist item (video unavailable, a failed save) is recorded
and the remaining items still download.

A link to a video inside a playlist (watch?v=...&list=...) downloads only that
video ("noplaylist"). A link to the playlist itself still downloads the list.

Cancel: `should_stop()` is checked while downloading and before each item is
saved. When it returns True, JobCancelled is raised: the item in progress is
not saved (no file, no row, no song ID used); items saved before stay.

Keeping this isolated means the rest of the app never imports yt-dlp directly.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import yt_dlp
from yt_dlp.postprocessor import PostProcessor
from yt_dlp.utils import DownloadCancelled, DownloadError, unsmuggle_url

from app.services.errors import IngestError, JobCancelled

logger = logging.getLogger(__name__)

# File extensions we treat as the downloaded audio / the cover image.
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".opus", ".ogg", ".flac", ".aac", ".wav", ".webm", ".mka"}
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")

# yt-dlp error text can contain terminal colour codes; strip them.
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

MAX_URL_LENGTH = 2000


@dataclass
class DownloadedItem:
    """One finished item (a single track, or one entry of a playlist)."""

    audio_path: Path
    thumbnail_path: Optional[Path]
    info: dict[str, Any]


@dataclass
class Progress:
    """Download progress of the item currently being fetched."""

    percent: int                      # 0-100 for the current item
    item_index: Optional[int]         # 1-based position in a playlist; None for a single item
    item_total: Optional[int]         # number of items in the playlist; None for a single item


@dataclass
class DownloadReport:
    """What happened to the items that were NOT saved."""

    # Items skipped on purpose, with the reason (none at the moment).
    skipped: list[str] = field(default_factory=list)
    # Items that failed, with the reason (video unavailable, could not be saved...).
    failed: list[str] = field(default_factory=list)


def validate_url(url: str) -> str:
    """Accept only full http(s) URLs. Returns the trimmed URL or raises IngestError."""
    cleaned = (url or "").strip()
    if len(cleaned) > MAX_URL_LENGTH:
        raise IngestError(f"The URL is too long (limit {MAX_URL_LENGTH} characters).")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise IngestError("Enter a full URL starting with http:// or https://")
    return cleaned


def plain_url(url: str) -> str:
    """Remove the internal data yt-dlp sometimes attaches to a URL ("smuggling")."""
    return unsmuggle_url(url)[0]


def _clean_message(text: str) -> str:
    """Reduce a yt-dlp message to one readable line for the web page."""
    stripped = _ANSI.sub("", str(text)).strip()
    last_line = stripped.splitlines()[-1] if stripped else "Download failed."
    return last_line.removeprefix("ERROR: ").strip() or "Download failed."


class _ErrorCollector:
    """
    Logger object handed to yt-dlp. Instead of printing, it remembers the error
    messages yt-dlp reports (video unavailable, HTTP 404, unsupported URL...), so
    they can be shown to the user. Everything else is ignored or sent to the
    normal Python log.
    """

    def __init__(self) -> None:
        self.errors: list[str] = []

    def debug(self, message: str) -> None:  # yt-dlp sends info messages here too
        pass

    def info(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        logger.warning("yt-dlp: %s", _clean_message(message))

    def error(self, message: str) -> None:
        self.errors.append(_clean_message(message))


class _ItemProcessor(PostProcessor):
    """
    A yt-dlp "post-processor" that runs once per finished item, after yt-dlp has
    converted the audio and moved it into place. It hands the item to our own
    `on_item` callback, and records (instead of raising) any failure so that the
    rest of a playlist keeps downloading.
    """

    def __init__(self, on_item: Callable[[DownloadedItem], None], failed: list[str],
                 should_stop: Callable[[], bool]) -> None:
        super().__init__()
        self._on_item = on_item
        self._failed = failed
        self._should_stop = should_stop

    def run(self, information: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
        filepath = information.get("filepath")
        # In a playlist, name the item in the message so the user knows which one failed.
        label = information.get("title") or information.get("id") or "item"
        prefix = f"{label}: " if information.get("n_entries") else ""

        if not filepath or not Path(filepath).is_file():
            self._failed.append(f"{prefix}the audio file was not produced.")
            return [], information

        audio_path = Path(filepath)
        if self._should_stop():
            # Cancelled: this item is discarded, not saved.
            audio_path.unlink(missing_ok=True)
            raise DownloadCancelled("cancelled by the user")
        try:
            self._on_item(
                DownloadedItem(
                    audio_path=audio_path,
                    thumbnail_path=_find_thumbnail(audio_path),
                    info=information,
                )
            )
        except IngestError as exc:
            self._failed.append(f"{prefix}{exc}")
            audio_path.unlink(missing_ok=True)  # do not leave a failed item's audio behind
        except Exception:
            logger.exception("Unexpected error while saving %s", label)
            self._failed.append(f"{prefix}unexpected error while saving (see the server logs).")
            audio_path.unlink(missing_ok=True)
        return [], information


def download_audio(
    url: str,
    workdir: Path,
    audio_format: str,
    on_item: Callable[[DownloadedItem], None],
    on_progress: Callable[[Progress], None],
    on_stage: Callable[[str], None],
    should_stop: Callable[[], bool] = lambda: False,
) -> DownloadReport:
    """
    Download `url` (a single track or a playlist) into `workdir`.

    on_item:          called once per finished item with the converted audio file.
                      It saves the item; it may raise IngestError for an expected
                      failure, which is recorded without stopping a playlist.
    on_progress:      called with the current item's download progress.
    on_stage:         called with a short stage name such as "converting".
    should_stop:      returns True once the user has cancelled the job.

    Returns a report of skipped and failed items. Raises IngestError only when
    yt-dlp itself cannot run at all.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    skipped: list[str] = []
    failed: list[str] = []
    collector = _ErrorCollector()

    def progress_hook(data: dict[str, Any]) -> None:
        if should_stop():
            raise DownloadCancelled("cancelled by the user")
        item = data.get("info_dict") or {}
        index, total = item.get("playlist_index"), item.get("n_entries")
        status = data.get("status")
        if status == "downloading":
            size = data.get("total_bytes") or data.get("total_bytes_estimate")
            done = data.get("downloaded_bytes")
            if size and done is not None:
                on_progress(Progress(max(0, min(99, int(done * 100 / size))), index, total))
        elif status == "finished":
            on_progress(Progress(100, index, total))

    def postprocessor_hook(data: dict[str, Any]) -> None:
        # Fires for each post-processing step; only the ffmpeg conversion matters here.
        if data.get("status") == "started" and "ExtractAudio" in str(data.get("postprocessor", "")):
            on_stage("converting")

    # Convert to the configured format. "best" keeps the original stream.
    extract_audio: dict[str, Any] = {
        "key": "FFmpegExtractAudio",
        "preferredcodec": audio_format,
    }
    if audio_format != "best":
        extract_audio["preferredquality"] = "0"  # 0 = best quality (VBR for mp3)

    options: dict[str, Any] = {
        "format": "bestaudio/best",
        # A video link that also names a playlist (&list=...) gets only the video.
        "noplaylist": True,
        # %(id)s keeps the working file name simple and collision-free; the
        # final, human-readable name is chosen later from the cleaned metadata.
        "outtmpl": str(workdir / "%(id)s.%(ext)s"),
        "writethumbnail": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": collector,
        # One unavailable video must not stop the rest of a playlist. The error is
        # still reported (to `collector`) instead of being lost.
        "ignoreerrors": True,
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [postprocessor_hook],
        "postprocessors": [
            # Convert the thumbnail (often WebP) to JPEG before the download.
            {"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"},
            extract_audio,
            # No FFmpegMetadata step: yt-dlp's own tags (description, purl...)
            # are not wanted. The server writes the tags from library.db.
        ],
    }

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            # "after_move": runs per item after conversion, with info["filepath"]
            # pointing at the final converted audio file.
            ydl.add_post_processor(_ItemProcessor(on_item, failed, should_stop), when="after_move")
            ydl.extract_info(url, download=True)
    except DownloadCancelled as exc:
        raise JobCancelled() from exc
    except DownloadError as exc:
        if should_stop():
            raise JobCancelled() from exc
        raise IngestError(_clean_message(exc)) from exc

    if should_stop():
        raise JobCancelled()

    # Problems yt-dlp reported itself (unavailable video, HTTP errors, unsupported URL).
    failed.extend(collector.errors)
    return DownloadReport(skipped=skipped, failed=failed)


def _find_thumbnail(audio_path: Path) -> Optional[Path]:
    """The cover image shares the audio file's base name (e.g. abc123.jpg)."""
    for extension in IMAGE_EXTENSIONS:
        candidate = audio_path.with_suffix(extension)
        if candidate.is_file():
            return candidate
    return None
