"""Dispatch board ordering and rendering."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from typing import Any

from .model import Job, JobError

KNOWN_STATUSES = {"queued", "assigned", "en-route", "done"}
NORMAL_PRIORITY = 2


def normalize_jobs(raw_jobs: Iterable[Mapping[str, Any]]) -> list[Job]:
    """Turn raw records into Jobs, applying the documented dispatch rules."""
    jobs: list[Job] = []
    positions: dict[str, int] = {}
    for raw in raw_jobs:
        job_id = str(raw.get("id", ""))
        if not job_id:
            raise JobError("job id must be non-empty")
        status = str(raw.get("status", "queued"))
        if status not in KNOWN_STATUSES:
            raise JobError(
                f"unknown status {status!r} for job {job_id}",
                job_id=job_id,
                status=status,
            )
        priority = raw.get("priority")
        job = Job(
            id=job_id,
            priority=NORMAL_PRIORITY if priority is None else int(priority),
            deadline=str(raw.get("deadline", "00:00")),
            status=status,
            eta_minutes=float(raw.get("eta_minutes", 0)),
        )
        if job_id in positions:
            jobs[positions[job_id]] = job
        else:
            positions[job_id] = len(jobs)
            jobs.append(job)
    return jobs


def order_jobs(jobs: list[Job]) -> list[Job]:
    """Return a new board order: urgent first, then deadline, then id."""
    return sorted(jobs, key=lambda job: (-job.priority, job.deadline, job.id))


def deadline_state(job: Job, as_of: str) -> str:
    """Classify a job relative to the board minute."""
    return "overdue" if job.deadline <= as_of else "on-time"


def display_eta(job: Job) -> int:
    """Whole-minute ETA, rounded up so the board never understates it."""
    return math.ceil(job.eta_minutes)


def board_payload(jobs: list[Job], as_of: str) -> dict[str, Any]:
    """Build the board feed payload without touching the caller's list."""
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
    """Render the machine-readable board feed."""
    return json.dumps(board_payload(jobs, as_of), indent=2, sort_keys=True)


def render_table(jobs: list[Job], as_of: str) -> str:
    """Render the human-readable board."""
    lines = ["ID     PRI  DEADLINE  STATE    ETA"]
    for job in order_jobs(jobs):
        lines.append(
            f"{job.id:<6} {job.priority:<4} {job.deadline:<9} "
            f"{deadline_state(job, as_of):<8} {display_eta(job)}m"
        )
    return "\n".join(lines)
