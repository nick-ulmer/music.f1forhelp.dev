"""
intake.py - the intake pipeline: URL in, tracks in _INTAKE out.

A job is one URL: a single track or a playlist (yt-dlp expands playlists).
yt-dlp downloads and converts the items one after another into a scratch folder
(_INTAKE/.tmp/<job>). As each item finishes, save_item() runs for it:

  1. take the site's metadata as given (title unchanged; artist and year
     only from the site's own fields; nothing is guessed)
  2. embed the thumbnail as cover art
  3. in ONE database transaction:
       - take meta.next_song_id and advance it
       - add the tracks row: status 'intake', folder '_INTAKE'
       - add the source_ids row (site + the site's id for the item)
       - write the tags, move the file to _INTAKE/Title [id].ext,
         store its size and hash (tagwriter.apply_track)
     If any part fails, the transaction is rolled back, so the song ID is not
     used up, and the file is removed: a failure never leaves a file without a
     row, or a row without a file.

There is no duplicate check: the same video can be added again on purpose.
Album and genre stay empty (they must match the albums/genres tables and are
chosen at review); the site's own album text, if any, goes into notes.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
from pathlib import Path
from typing import Optional

from app import db
from app.config import Settings
from app.jobs import Job
from app.services import tagging, tagwriter, ytdlp
from app.services.errors import IngestError

logger = logging.getLogger(__name__)

INTAKE_FOLDER = "_INTAKE"


def _next_id(value: str) -> str:
    number = int(value, 16) + 1
    if number > 0xFFFF:
        raise IngestError("No song IDs left (ffff reached).")
    return f"{number:04x}"


def save_item(item: ytdlp.DownloadedItem, settings: Settings, fallback_url: str) -> str:
    """Record and file one downloaded item. Returns its new song ID."""
    info = item.info
    meta = tagging.build_metadata(info)
    tagging.embed_cover(item.audio_path, item.thumbnail_path)
    facts = tagwriter.audio_facts(item.audio_path)

    # yt-dlp can attach internal data to a playlist item's URL ("smuggling");
    # strip it so the stored URL is the plain page URL.
    source_url = ytdlp.plain_url(info.get("webpage_url") or fallback_url)
    site = info.get("extractor_key")
    item_id = str(info["id"]) if info.get("id") else None
    extension = item.audio_path.suffix.lstrip(".").lower()
    notes = f"site album: {meta.album}" if meta.album else None
    now = db.now_utc_iso()

    target: Optional[Path] = None
    try:
        with db.connect(settings.db_path) as conn:
            # Take the write lock now, so two saves can never get the same ID.
            conn.execute("BEGIN IMMEDIATE")
            song_id = conn.execute(
                "SELECT value FROM meta WHERE key = 'next_song_id'").fetchone()[0]
            conn.execute("UPDATE meta SET value = ? WHERE key = 'next_song_id'", (_next_id(song_id),))
            conn.execute(
                """INSERT INTO tracks (song_id, folder, status, title, artist, year, source_url,
                                       extension, duration_s, bitrate_kbps, has_cover_art,
                                       added_at, updated_at, notes)
                   VALUES (?, ?, 'intake', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (song_id, INTAKE_FOLDER, meta.title, meta.artist, meta.year, source_url, extension,
                 facts["duration_s"], facts["bitrate_kbps"], facts["has_cover_art"], now, now, notes),
            )
            if site and item_id:
                conn.execute("INSERT INTO source_ids (song_id, site, item_id) VALUES (?, ?, ?)",
                             (song_id, site, item_id))
            target = settings.library_dir / conn.execute(
                "SELECT path FROM v_tracks WHERE song_id = ?", (song_id,)).fetchone()[0]
            tagwriter.apply_track(conn, settings.library_dir, song_id, item.audio_path)
    except tagwriter.TagWriteError as exc:
        _remove(target)
        raise IngestError(str(exc)) from exc
    except sqlite3.OperationalError as exc:
        _remove(target)
        raise IngestError(f"The database is busy or locked ({exc}). Try again.") from exc
    except Exception:
        _remove(target)
        raise
    logger.info("Added %s: %s - %s", song_id, meta.artist or "(no artist)", meta.title)
    return song_id


def _remove(path: Optional[Path]) -> None:
    """Remove a file that was moved into _INTAKE for a save that then failed."""
    if path is not None and path.is_file():
        path.unlink(missing_ok=True)


def ingest_url(job: Job, settings: Settings) -> None:
    """Run the pipeline for one job (one URL). Results are recorded on the job."""
    url = ytdlp.validate_url(job.url)

    # Each job gets its own scratch folder so leftovers cannot mix.
    workdir = settings.incoming_dir / job.id

    def on_item(item: ytdlp.DownloadedItem) -> None:
        job.update(stage="Saving", progress=100)
        song_id = save_item(item, settings, url)
        job.update(track_ids=[*job.track_ids, song_id], stage="Downloading", progress=0)

    def on_progress(progress: ytdlp.Progress) -> None:
        job.update(
            progress=progress.percent,
            item_index=progress.item_index,
            item_total=progress.item_total,
        )

    def on_stage(name: str) -> None:
        if name == "converting":
            job.update(stage="Converting")

    try:
        job.update(stage="Downloading", progress=0)
        report = ytdlp.download_audio(
            url=url,
            workdir=workdir,
            audio_format=settings.audio_format,
            on_item=on_item,
            on_progress=on_progress,
            on_stage=on_stage,
            should_stop=job.cancel_requested.is_set,
        )
        job.update(skipped=report.skipped, problems=report.failed)
    finally:
        # Never leave scratch files behind, whether we succeeded or not.
        shutil.rmtree(workdir, ignore_errors=True)
