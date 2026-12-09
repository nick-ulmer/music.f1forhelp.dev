"""
covers.py - embedded cover art: read it, convert new images to JPEG, write it.

Formats: MP3 and WAV (ID3 APIC frame), FLAC (picture block), Ogg/Opus
(METADATA_BLOCK_PICTURE comment), M4A (covr atom).

Every new cover is converted to JPEG with ffmpeg first, whatever the source
(PNG, WebP, a YouTube thumbnail...), so every file carries the same kind of
image. The image's size is kept.

Sources for a new cover (the editor):
* an uploaded image file
* an image link
* a video link: the video's thumbnail is used (found with yt-dlp, nothing
  is downloaded except the thumbnail)
"""

from __future__ import annotations

import base64
import logging
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Optional

import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, ID3NoHeaderError
from mutagen.wave import WAVE

logger = logging.getLogger(__name__)

# Largest image accepted from an upload or a link.
MAX_IMAGE_BYTES = 20 * 1024 * 1024
FETCH_TIMEOUT_S = 30


class CoverError(RuntimeError):
    """A user-facing problem with a cover image (bad file, link failed...)."""


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------
def read_cover(path: Path) -> Optional[tuple[bytes, str]]:
    """The embedded front cover (or the first picture) as (data, mime), or None."""
    ext = path.suffix.lower()
    try:
        if ext in (".mp3", ".wav"):
            tags = WAVE(path).tags if ext == ".wav" else ID3(path)
            if tags is None:
                return None
            frames = tags.getall("APIC")
            frames.sort(key=lambda f: f.type != 3)  # front cover first
            return (frames[0].data, frames[0].mime or "image/jpeg") if frames else None
        if ext == ".flac":
            pictures = sorted(FLAC(path).pictures, key=lambda p: p.type != 3)
            return (pictures[0].data, pictures[0].mime or "image/jpeg") if pictures else None
        if ext == ".m4a":
            audio = mutagen.File(path)
            covers = (audio.tags or {}).get("covr") if audio else None
            if not covers:
                return None
            cover = covers[0]
            mime = "image/png" if getattr(cover, "imageformat", None) == 14 else "image/jpeg"
            return bytes(cover), mime
        if ext in (".ogg", ".opus"):
            audio = mutagen.File(path)
            values = (audio.tags or {}).get("METADATA_BLOCK_PICTURE") if audio else None
            if not values:
                return None
            pictures = [Picture(base64.b64decode(v)) for v in values]
            pictures.sort(key=lambda p: p.type != 3)
            return pictures[0].data, pictures[0].mime or "image/jpeg"
    except ID3NoHeaderError:
        return None
    except Exception:
        logger.warning("Could not read cover art from %s", path, exc_info=True)
    return None


# ---------------------------------------------------------------------------
# Convert
# ---------------------------------------------------------------------------
def to_jpeg(data: bytes) -> bytes:
    """Convert any image ffmpeg can read to JPEG. Raises CoverError."""
    if not data:
        raise CoverError("The image is empty.")
    if len(data) > MAX_IMAGE_BYTES:
        raise CoverError(f"The image is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
    with tempfile.TemporaryDirectory() as tmp:
        source, target = Path(tmp) / "in", Path(tmp) / "out.jpg"
        source.write_bytes(data)
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(source),
             "-frames:v", "1", "-q:v", "2", "-pix_fmt", "yuvj444p", str(target)],
            capture_output=True, timeout=60,
        )
        if result.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
            raise CoverError("This is not an image that can be used as cover art.")
        return target.read_bytes()


# ---------------------------------------------------------------------------
# Fetch from a link
# ---------------------------------------------------------------------------
def _open(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        return urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_S)
    except Exception as exc:
        raise CoverError(f"Could not fetch the link ({exc}).") from exc


def _read_image(response) -> bytes:
    data = response.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise CoverError(f"The image is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
    return data


def _video_thumbnail_url(url: str) -> Optional[str]:
    """The thumbnail address yt-dlp reports for a video link, or None."""
    import yt_dlp  # only needed here

    options = {"quiet": True, "no_warnings": True, "noplaylist": True,
               "skip_download": True, "logger": _QuietLogger()}
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    if info.get("thumbnail"):
        return info["thumbnail"]
    thumbs = [t for t in info.get("thumbnails") or [] if t.get("url")]
    if not thumbs:
        return None
    # Largest known size, else the last one (yt-dlp lists them worst to best).
    thumbs.sort(key=lambda t: (t.get("preference") or 0, (t.get("width") or 0) * (t.get("height") or 0)))
    return thumbs[-1]["url"]


class _QuietLogger:
    def debug(self, message: str) -> None: pass
    def info(self, message: str) -> None: pass
    def warning(self, message: str) -> None: pass
    def error(self, message: str) -> None: pass


def fetch_cover(url: str) -> bytes:
    """
    A JPEG cover from a link: a link that serves an image is used directly;
    any other link is treated as a video and its thumbnail is used.
    Raises CoverError.
    """
    with _open(url) as response:
        is_image = (response.headers.get_content_type() or "").startswith("image/")
        if is_image:
            return to_jpeg(_read_image(response))
    thumbnail = _video_thumbnail_url(url)
    if not thumbnail:
        raise CoverError("The link is neither an image nor a video with a thumbnail.")
    with _open(thumbnail) as response:
        return to_jpeg(_read_image(response))


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------
def write_cover(path: Path, jpeg: Optional[bytes]) -> None:
    """
    Replace the embedded pictures with `jpeg` as the front cover, or remove
    them all when `jpeg` is None. Other tags are left as they are.
    """
    ext = path.suffix.lower()
    if ext == ".mp3":
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.delall("APIC")
        if jpeg:
            tags.add(APIC(encoding=1, mime="image/jpeg", type=3, desc="Cover", data=jpeg))
        tags.save(path, v1=0, v2_version=3)
    elif ext == ".wav":
        audio = WAVE(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags.delall("APIC")
        if jpeg:
            audio.tags.add(APIC(encoding=1, mime="image/jpeg", type=3, desc="Cover", data=jpeg))
        audio.save(v2_version=3)
    elif ext == ".flac":
        audio = FLAC(path)
        audio.clear_pictures()
        if jpeg:
            audio.add_picture(_picture(jpeg))
        audio.save()
    elif ext in (".ogg", ".opus"):
        audio = mutagen.File(path)
        if audio is None:
            raise CoverError(f"cannot open {path.name}")
        if audio.tags is None:
            audio.add_tags()
        for key in ("METADATA_BLOCK_PICTURE", "COVERART"):  # COVERART: old, unofficial
            if key in audio.tags:
                del audio.tags[key]
        if jpeg:
            audio.tags["METADATA_BLOCK_PICTURE"] = [base64.b64encode(_picture(jpeg).write()).decode("ascii")]
        audio.save()
    elif ext == ".m4a":
        from mutagen.mp4 import MP4, MP4Cover

        audio = MP4(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags.pop("covr", None)
        if jpeg:
            audio.tags["covr"] = [MP4Cover(jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()
    else:
        raise CoverError(f"cover art is not supported for {ext} files")


def _picture(jpeg: bytes) -> Picture:
    picture = Picture()
    picture.type = 3  # front cover
    picture.mime = "image/jpeg"
    picture.desc = "Cover"
    picture.data = jpeg
    return picture
