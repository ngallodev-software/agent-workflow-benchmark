"""Interruption and resume driver for the recovery pilot (P4).

The driver executes a benchmark run in a child process, interrupts it after a
chosen amount of durable evidence exists, resumes the same run, and records
whether recovery succeeded without duplicating completed work.
"""

from __future__ import annotations

import multiprocessing
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from agent_workflow.util import sha256_file, utc_now
from .common import read_object

INTERRUPTION_SCHEMA = "agent-workflow/modernization-pilot-interruption/v1"


def phase_record_count(run_dir: Path) -> int:
    """Count terminal phase records already written under a run directory."""
    return len(list(Path(run_dir).glob("ps/*/a*/ph/*/phase.json")))


def pair_record_count(run_dir: Path) -> int:
    """Count durable pair records under a run directory."""
    return len(list(Path(run_dir).glob("ps/*/pair.json")))


def _default_runner(plan_path: Path, settings: Any) -> Mapping[str, Any]:
    from .runner import execute_run

    return execute_run(plan_path, settings=settings)


def _child_entry(
    runner: Callable[[Path, Any], Mapping[str, Any]],
    plan_path: Path,
    settings: Any,
    queue: Any,
) -> None:
    try:
        state = runner(plan_path, settings)
        queue.put({"state": dict(state) if isinstance(state, Mapping) else state, "error": None})
    except BaseException as error:  # pragma: no cover - process boundary
        queue.put({"state": None, "error": f"{type(error).__name__}: {error}"})


def run_with_interruption(
    plan_path: Path,
    *,
    settings: Any = None,
    interrupt_after_phase_records: int = 1,
    poll_seconds: float = 0.05,
    timeout_seconds: float = 3600,
    runner: Callable[[Path, Any], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run, interrupt after durable phase evidence, then resume.

    Returns a receipt with recovery success, duplicate execution and state
    integrity observations. The child is killed with SIGKILL to model a crash,
    not a graceful shutdown.
    """
    if interrupt_after_phase_records < 1:
        raise ValueError("interrupt_after_phase_records must be at least 1")
    plan_path = Path(plan_path).resolve()
    plan = read_object(plan_path)
    run_dir = Path(str(plan["coordinator"]["run_dir"]))
    selected_runner = runner or _default_runner

    method = "fork" if "fork" in multiprocessing.get_all_start_methods() else None
    context = multiprocessing.get_context(method) if method else multiprocessing.get_context()
    queue = context.Queue()
    process = context.Process(
        target=_child_entry, args=(selected_runner, plan_path, settings, queue)
    )
    process.start()
    started = time.monotonic()
    interrupted = False
    observed_phase_records = 0
    try:
        while process.is_alive():
            observed_phase_records = phase_record_count(run_dir)
            if observed_phase_records >= interrupt_after_phase_records:
                process.kill()
                interrupted = True
                break
            if time.monotonic() - started > timeout_seconds:
                process.kill()
                raise TimeoutError(
                    "interruption driver timed out before durable phase evidence appeared"
                )
            time.sleep(poll_seconds)
    finally:
        process.join(timeout=10)
        if process.is_alive():  # pragma: no cover - defensive
            process.kill()
            process.join()

    before_resume = {
        path: sha256_file(path) for path in run_dir.glob("ps/*/pair.json")
    }
    receipt: dict[str, Any] = {
        "schema": INTERRUPTION_SCHEMA,
        "run_id": plan.get("run_id"),
        "interrupted": interrupted,
        "interrupt_after_phase_records": interrupt_after_phase_records,
        "phase_records_at_interrupt": observed_phase_records,
        "child_exitcode": process.exitcode,
        "pairs_before_resume": len(before_resume),
        "interrupted_at": utc_now(),
    }

    if interrupted:
        resumed = selected_runner(plan_path, settings)
        receipt["resume_state"] = (
            resumed.get("state") if isinstance(resumed, Mapping) else None
        )
        after_resume = {
            path: sha256_file(path) for path in run_dir.glob("ps/*/pair.json")
        }
        rewritten = sorted(
            str(path)
            for path, digest in before_resume.items()
            if after_resume.get(path) != digest
        )
        receipt["pairs_after_resume"] = len(after_resume)
        receipt["duplicate_pair_records"] = len(rewritten)
        receipt["rewritten_pair_records"] = rewritten
        receipt["recovery_success"] = receipt["resume_state"] == "executed"
        receipt["state_integrity"] = receipt["duplicate_pair_records"] == 0
    else:
        from queue import Empty

        try:
            result = queue.get(timeout=10)
        except Empty:
            result = {"state": None, "error": "child produced no result"}
        receipt["resume_state"] = (result.get("state") or {}).get("state") if isinstance(result.get("state"), Mapping) else None
        receipt["child_error"] = result.get("error")
        receipt["recovery_success"] = None
        receipt["state_integrity"] = receipt["child_error"] is None
    receipt["recorded_at"] = utc_now()
    return receipt
