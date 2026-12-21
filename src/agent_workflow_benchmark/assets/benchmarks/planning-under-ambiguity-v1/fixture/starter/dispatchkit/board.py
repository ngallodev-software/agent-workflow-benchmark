"""Dispatch board ordering and rendering."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from .model import Job, JobError

KNOWN_STATUSES = {"queued", "assigned", "en-route", "done"}


def normalize_jobs(raw_jobs: Iterable[Mapping[str, Any]]) -> list[Job]:
    """Turn raw records into Jobs, applying the dispatch defaults."""
    jobs: list[Job] = []
    seen: set[str] = set()
    for raw in raw_jobs:
        job_id = str(raw.get("id", ""))
        if job_id in seen:
            continue
        seen.add(job_id)
        status = str(raw.get("status", "queued"))
        if status not in KNOWN_STATUSES:
            status = "other"
        jobs.append(
            Job(
                id=job_id,
                priority=int(raw.get("priority") or 0),
                deadline=str(raw.get("deadline", "00:00")),
                status=status,
                eta_minutes=float(raw.get("eta_minutes", 0)),
            )
        )
    return jobs


def order_jobs(jobs: list[Job]) -> list[Job]:
    """Return the board order."""
    jobs.sort(key=lambda job: (job.priority, job.id))
    return jobs


def deadline_state(job: Job, as_of: str) -> str:
    """Classify a job relative to the board minute."""
    return "overdue" if job.deadline < as_of else "on-time"


def display_eta(job: Job) -> int:
    """Whole-minute ETA for the board."""
    return int(job.eta_minutes)


def board_payload(jobs: list[Job], as_of: str) -> dict[str, Any]:
    """Build the board feed payload."""
    ordered = order_jobs(jobs)
    return {
        "as_of": as_of,
        "jobs": [
            {
                "id": job.id,
                "priority": job.priority,
                "deadline": job.deadline,
                "status": job.status,
                "state": deadline_state(job, as_of),
                "eta_minutes": display_eta(job),
            }
            for job in ordered
        ],
    }


def render_board(jobs: list[Job], as_of: str) -> str:
    """Render the human-readable board."""
    lines = ["ID     PRI  DEADLINE  STATE    ETA"]
    for job in order_jobs(jobs):
        lines.append(
            f"{job.id:<6} {job.priority:<4} {job.deadline:<9} "
            f"{deadline_state(job, as_of):<8} {display_eta(job)}m"
        )
    return "\n".join(lines)
