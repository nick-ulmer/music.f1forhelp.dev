"""
ingest.py - the intake pipeline: URL in, tagged files + database rows out.

A job is one URL: a single track or a playlist (yt-dlp expands playlists).
yt-dlp downloads and converts the items one after another into a private
scratch folder. As each item finishes, these steps run for it right away:
  1. clean the metadata and write tags (and cover art) into the file
  2. move the file to its final place:  <music_dir>/<Artist>/<Title>.<ext>
  3. hash the finished file and insert the row into the tracks table

If an item fails, it is reported on the job and the next item still runs. The
scratch folder is always removed, and a file that was already moved into the
library is deleted again if its row could not be saved, so a failure never
leaves a file without a database row.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Callable, Optional

from app import db
from app.config import Settings
from app.jobs import Job
from app.services import library, tagging, ytdlp
from app.services.errors import IngestError

logger = logging.getLogger(__name__)

def make_duplicate_check(db_path: Path) -> Callable[[dict[str, Any]], Optional[str]]:
    """
    Build the function that tells yt-dlp to skip items already in the library.

    An item is identified by the site (yt-dlp "extractor") plus that site's own
    id, so the same YouTube video added through two different URL forms is
    still recognised as the same item.
    """

    def duplicate_reason(info: dict[str, Any]) -> Optional[str]:
        site, item_id = info.get("extractor_key"), info.get("id")
        if not site or not item_id:
            return None
        existing = db.find_by_source(db_path, str(site), str(item_id))
        if existing is None:
            return None
        return (
            f'Already in your library: "{existing["artist"]} - {existing["title"]}" '
            f"(track #{existing['id']})."
        )

    return duplicate_reason


def save_item(item: ytdlp.DownloadedItem, settings: Settings, fallback_url: str) -> int:
    """Tag, file and record one downloaded item. Returns the new track id."""
    meta = tagging.build_metadata(item.info)
    source_url = item.info.get("webpage_url") or fallback_url
    tagging.write_tags(item.audio_path, meta, item.thumbnail_path, source_url=source_url)

    extension = item.audio_path.suffix.lstrip(".").lower()
    final_path = library.destination_for(settings.music_dir, meta.artist, meta.title, extension)
    inserted = False
    try:
        # The scratch folder is inside the music folder, so this is a rename.
        shutil.move(str(item.audio_path), str(final_path))
        duration = tagging.read_duration(final_path) or meta.duration_seconds
        try:
            track_id = db.insert_track(
                settings.db_path,
                file_path=library.relative_posix(final_path, settings.music_dir),
                title=meta.title,
                artist=meta.artist,
                album=meta.album,
                duration_seconds=duration,
                format=extension,
                size_bytes=final_path.stat().st_size,
                sha256=library.sha256_file(final_path),
                source_url=source_url,
                source_site=item.info.get("extractor_key"),
                source_id=str(item.info["id"]) if item.info.get("id") else None,
            )
        except sqlite3.IntegrityError as exc:
            # Lost a race with another insert of the same item.
            raise IngestError("That track is already in your library.") from exc
        inserted = True
        logger.info("Added track %s: %s - %s", track_id, meta.artist, meta.title)
        return track_id
    finally:
        # A file moved into the library without a saved row is removed again.
        if not inserted and final_path.exists():
            final_path.unlink(missing_ok=True)
            library.remove_empty_parents(final_path, settings.music_dir)


def ingest_url(job: Job, settings: Settings) -> None:
    """Run the pipeline for one job (one URL). Results are recorded on the job."""
    url = ytdlp.validate_url(job.url)

    # Each job gets its own scratch folder so concurrent leftovers cannot mix.
    workdir = settings.incoming_dir / job.id

    def on_item(item: ytdlp.DownloadedItem) -> None:
        job.update(stage="Saving", progress=100)
        track_id = save_item(item, settings, url)
        job.update(track_ids=[*job.track_ids, track_id], stage="Downloading", progress=0)

    def on_progress(progress: ytdlp.Progress) -> None:
        job.update(
            progress=progress.percent,
            item_index=progress.item_index,
            item_total=progress.item_total,
        )

    def on_stage(name: str) -> None:
        # Map yt-dlp's step names to the wording shown in the web page.
        if name == "converting":
            job.update(stage="Converting")

    try:
        job.update(stage="Downloading", progress=0)
        report = ytdlp.download_audio(
            url=url,
            workdir=workdir,
            audio_format=settings.audio_format,
            duplicate_reason=make_duplicate_check(settings.db_path),
            on_item=on_item,
            on_progress=on_progress,
            on_stage=on_stage,
        )
        job.update(skipped=report.skipped, problems=report.failed)
    finally:
        # Never leave scratch files behind, whether we succeeded or not.
        shutil.rmtree(workdir, ignore_errors=True)
