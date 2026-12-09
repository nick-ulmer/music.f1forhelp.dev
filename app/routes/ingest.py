"""
ingest.py (routes) - adding tracks and following their progress.

New tracks land in _INTAKE with status 'intake' (see services/intake.py).

POST /ingest           add one or more URLs (single tracks or playlists); one job per URL
GET  /jobs             recent jobs, newest first
GET  /jobs/{job_id}    one job's status
POST /jobs/{job_id}/cancel   stop a queued or running job

Authentication is NOT declared here; the central router in routes/__init__.py
applies it to every router in this group at once.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.services import ytdlp
from app.services.errors import IngestError

router = APIRouter(tags=["ingest"])


class IngestRequest(BaseModel):
    """Body of POST /ingest."""

    urls: list[str] = Field(
        min_length=1,
        max_length=100,
        description="URLs to add. Each can be a single track or a playlist.",
    )


@router.post("/ingest", status_code=202)
def ingest(body: IngestRequest, request: Request) -> list[dict[str, Any]]:
    """
    Queue one job per URL. Returns the jobs immediately (HTTP 202 Accepted);
    poll GET /jobs/{id} to follow each one. Blank entries are ignored. A URL
    given twice is downloaded twice (duplicates are allowed). If any URL is
    invalid, nothing is queued and the response is 400.
    """
    urls: list[str] = []
    for raw in body.urls:
        if not raw.strip():
            continue
        try:
            url = ytdlp.validate_url(raw)
        except IngestError as exc:
            raise HTTPException(status_code=400, detail=f"{raw.strip()[:200]}: {exc}")
        urls.append(url)
    if not urls:
        raise HTTPException(status_code=400, detail="Enter at least one URL.")
    return [request.app.state.jobs.submit(url).to_dict() for url in urls]


@router.get("/jobs")
def list_jobs(request: Request) -> list[dict[str, Any]]:
    """Recent jobs, newest first (kept in memory; cleared on restart)."""
    return [job.to_dict() for job in request.app.state.jobs.list_recent()]


@router.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request) -> dict[str, Any]:
    """Status of one job: queued, running, done or failed."""
    job = request.app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job.to_dict()


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request) -> dict[str, Any]:
    """
    Cancel a job. Queued: it never starts. Running: it stops at the next check;
    the item being downloaded is discarded (no file, no row, no song ID used)
    and the items already added stay. A finished job is returned unchanged.
    """
    job = request.app.state.jobs.cancel(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job.to_dict()
