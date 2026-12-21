"""Job model and loading for dispatchkit."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class JobError(ValueError):
    """Raised when a job record cannot be put on the dispatch board."""

    def __init__(
        self,
        message: str,
        *,
        job_id: str | None = None,
        status: str | None = None,
    ) -> None:
        self.job_id = job_id
        self.status = status
        super().__init__(message)


@dataclass(frozen=True)
class Job:
    """One dispatchable job."""

    id: str
    priority: int
    deadline: str
    status: str
    eta_minutes: float


def load_jobs(path: Path) -> list[dict[str, Any]]:
    """Load raw job records from a JSON file."""
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("jobs"), list):
        raise JobError("jobs file must be an object with a 'jobs' list")
    return [item for item in value["jobs"] if isinstance(item, dict)]
