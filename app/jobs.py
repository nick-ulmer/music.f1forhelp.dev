"""
jobs.py - a tiny in-memory job queue with one background worker thread.

Why a queue: downloading and converting a track takes seconds to minutes, far
too long to hold an HTTP request open. The web page submits URLs, gets job ids
back immediately, and then polls for each job's status.

One job = one submitted URL. A URL can be a single track or a playlist; a
playlist job saves several tracks and reports them all in `track_ids`.

Why ONE worker: downloads run one at a time. That keeps CPU and bandwidth use
predictable and means two downloads can never race to write the same file.

Cancel: a queued job is dropped before it starts. A running job stops at the
next check (during a download, before an item is saved); the item in progress
is discarded and the items already saved stay.

Limits of this first version (by design):
* Jobs live in memory only. Restarting the server forgets the job list and any
  queued-but-not-started work. Finished tracks are safe: they are in the
  database and on disk.
* Only the most recent `max_history` jobs are kept.
"""

from __future__ import annotations

import logging
import queue
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app.db import now_utc_iso
from app.services.errors import IngestError, JobCancelled

logger = logging.getLogger(__name__)

# Job lifecycle: queued -> running -> done | failed | cancelled
QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
FINISHED = (DONE, FAILED, CANCELLED)


@dataclass
class Job:
    """One requested download and its live status."""

    id: str
    url: str
    status: str = QUEUED
    # Short human-readable description of what is happening right now.
    stage: str = "Waiting in queue"
    # 0-100 for the item currently being downloaded.
    progress: int = 0
    # Playlists only: which item is being worked on (1-based) and how many there are.
    item_index: Optional[int] = None
    item_total: Optional[int] = None
    # Set when status == "failed"; safe to show to the user.
    error: Optional[str] = None
    # Song IDs of the tracks added to _INTAKE (several for a playlist).
    track_ids: list[str] = field(default_factory=list)
    # Items not saved: skipped on purpose and failed ones,
    # each as a readable message. Also filled when the job as a whole succeeded.
    skipped: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=now_utc_iso)
    finished_at: Optional[str] = None
    # Set by cancel(); the download checks it between steps.
    cancel_requested: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)
    # The worker thread writes and web threads read, so guard changes.
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def update(self, **changes: Any) -> None:
        """Change several fields atomically, e.g. job.update(stage="tagging")."""
        with self._lock:
            for name, value in changes.items():
                setattr(self, name, value)

    def to_dict(self) -> dict[str, Any]:
        """A consistent snapshot for JSON responses."""
        with self._lock:
            return {
                "id": self.id,
                "url": self.url,
                "status": self.status,
                "stage": self.stage,
                "progress": self.progress,
                "item_index": self.item_index,
                "item_total": self.item_total,
                "error": self.error,
                "track_ids": list(self.track_ids),
                "skipped": list(self.skipped),
                "problems": list(self.problems),
                "created_at": self.created_at,
                "finished_at": self.finished_at,
            }


class JobManager:
    """Owns the queue, the worker thread and the recent-jobs list."""

    def __init__(self, process: Callable[[Job], None], max_history: int = 100) -> None:
        # `process(job)` does the actual work and records its results on the job
        # (track_ids, skipped, problems).
        self._process = process
        self._max_history = max_history
        self._queue: "queue.Queue[Optional[Job]]" = queue.Queue()
        self._jobs: "OrderedDict[str, Job]" = OrderedDict()
        self._jobs_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        """Start the worker thread (called once at app startup)."""
        self._thread = threading.Thread(target=self._worker, name="job-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Ask the worker to finish its current job and exit (app shutdown)."""
        if self._thread is not None:
            self._queue.put(None)  # sentinel value meaning "stop"
            self._thread.join(timeout=5)

    # -- public API used by the routes -------------------------------------
    def submit(self, url: str) -> Job:
        """Queue a new download and return its Job right away."""
        job = Job(id=uuid.uuid4().hex[:12], url=url)
        with self._jobs_lock:
            self._jobs[job.id] = job
            self._trim_history()
        self._queue.put(job)
        return job

    def cancel(self, job_id: str) -> Optional[Job]:
        """
        Ask a job to stop. A queued job is marked cancelled at once (the worker
        skips it); a running job stops at its next check. Finished jobs are
        left as they are. Returns the job, or None if the id is unknown.
        """
        job = self.get(job_id)
        if job is None:
            return None
        job.cancel_requested.set()
        with job._lock:
            if job.status == QUEUED:
                job.status, job.stage, job.finished_at = CANCELLED, "Cancelled", now_utc_iso()
            elif job.status == RUNNING:
                job.stage = "Cancelling"
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._jobs_lock:
            return self._jobs.get(job_id)

    def list_recent(self) -> list[Job]:
        """Jobs newest first."""
        with self._jobs_lock:
            return list(reversed(self._jobs.values()))

    # -- internals ----------------------------------------------------------
    def _trim_history(self) -> None:
        """Forget the oldest FINISHED jobs once the list grows too long."""
        while len(self._jobs) > self._max_history:
            oldest_finished = next(
                (jid for jid, j in self._jobs.items() if j.status in FINISHED), None
            )
            if oldest_finished is None:
                break  # everything is still active; keep it all
            del self._jobs[oldest_finished]

    def _worker(self) -> None:
        """Take jobs off the queue one at a time until told to stop."""
        while True:
            job = self._queue.get()
            if job is None:
                return
            if job.cancel_requested.is_set():
                continue  # cancelled while it was waiting
            self._run(job)

    def _run(self, job: Job) -> None:
        job.update(status=RUNNING, stage="Starting", progress=0)
        try:
            self._process(job)
            if not job.track_ids and job.problems:
                # Nothing was saved and something went wrong: report a failure.
                job.update(
                    status=FAILED, stage="Failed", error="\n".join(job.problems),
                    finished_at=now_utc_iso(),
                )
            else:
                job.update(status=DONE, stage="Done", progress=100, finished_at=now_utc_iso())
        except JobCancelled:
            n = len(job.track_ids)
            job.update(status=CANCELLED, stage=f"Cancelled ({n} added before cancel)",
                       finished_at=now_utc_iso())
        except IngestError as exc:
            # Expected failure: show its message to the user.
            job.update(status=FAILED, stage="Failed", error=str(exc), finished_at=now_utc_iso())
        except Exception:
            # Unexpected: log everything, show the user a generic message.
            logger.exception("Job %s crashed", job.id)
            job.update(
                status=FAILED, stage="Failed",
                error="Unexpected server error. Check the server logs for details.",
                finished_at=now_utc_iso(),
            )
