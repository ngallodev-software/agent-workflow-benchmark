"""Phase-execution adapters for the benchmark runner.

This module is the only benchmark module that imports Agent-Workflow's run
lifecycle API. The runner selects an adapter from the treatment
``runner_kind`` and calls ``prepare``, ``execute`` and ``collect_events``; the
measurement contract itself stays independent of the harness under test.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from agent_workflow.config import Settings
from agent_workflow.errors import WorkflowError
from agent_workflow.process import EnvironmentPolicy, run
from agent_workflow.delegation import delegate as delegate_agent_run
from agent_workflow.agent_runs import observe as observe_agent_run
from agent_workflow.agent_run_control import terminate as terminate_agent_run
from agent_workflow.agent_run_paths import AgentRunPaths
from agent_workflow.state import TERMINAL_STATUSES, run_dir as agent_workflow_run_dir
from agent_workflow.util import atomic_write_json, sha256_file, utc_now
from .common import format_argv, read_object
from .contracts import BENCHMARK_PHASE_DELTA_SCHEMA, validate_value
from .events import append_event
from .metrics import load_usage, normalize_usage
from ..measurement.adapters import EventDraft, record_events
from ..measurement.recording import artifact_ref, observed_tool_items

TERMINAL_PHASE_STATES = {"completed", "task_failed", "infrastructure_failed", "timed_out"}


AGENT_WORKFLOW_EXECUTOR_ALIASES = {"codex-cli": "codex", "claude-code-cli": "claude"}


_PHASE_FS_IDS = {
    "analyze-plan": "p1",
    "implement": "p2",
    "verify-repair": "p3",
}


def _phase_fs_id(phase_id: str) -> str:
    known = _PHASE_FS_IDS.get(phase_id)
    if known is not None:
        return known
    return "p-" + hashlib.sha256(phase_id.encode("utf-8")).hexdigest()[:8]


def _phase_dir(arm: Mapping[str, Any], phase_id: str) -> Path:
    return Path(str(arm["stage_dir"])) / "ph" / _phase_fs_id(phase_id)


def _prompt_for(arm: Mapping[str, Any], phase_id: str) -> Path:
    for item in arm["prompts"]:
        if item["phase_id"] == phase_id:
            return Path(item["path"])
    raise WorkflowError(f"arm has no prompt for phase {phase_id}")


def _render_command(
    plan: Mapping[str, Any], pair: Mapping[str, Any], attempt: Mapping[str, Any],
    arm: Mapping[str, Any], phase: Mapping[str, Any],
) -> tuple[list[str], dict[str, str], Path, str | None]:
    worktree = Path(arm["worktree"])
    stage = Path(arm["stage_dir"])
    prompt_file = _prompt_for(arm, str(phase["id"]))
    phase_dir = _phase_dir(arm, str(phase["id"]))
    phase_dir.mkdir(parents=True, exist_ok=True)
    usage_file = phase_dir / "usage.json"
    values = {
        "run_id": str(plan["run_id"]), "benchmark_id": str(plan["benchmark_id"]),
        "pair_id": str(pair["pair_id"]), "case_id": str(pair["case_id"]),
        "repetition": str(pair["repetition"]), "attempt": str(attempt["attempt"]),
        "attempt_id": str(attempt["attempt_id"]), "pair_nonce": str(attempt["pair_nonce"]),
        "arm": str(arm["arm"]), "slot": str(arm["slot"]), "phase_id": str(phase["id"]),
        "model": str(plan["executor"]["model"]), "effort": str(plan["executor"].get("effort") or ""),
        "worktree": str(worktree), "stage_dir": str(stage), "phase_dir": str(phase_dir),
        "prompt_file": str(prompt_file), "usage_file": str(usage_file),
        "suite": str(plan["coordinator"]["suite_dir"]), "run_dir": str(plan["coordinator"]["run_dir"]),
    }
    argv = format_argv(plan["executor"]["argv_template"], values)
    sandbox = plan["executor"]["sandbox"]
    if sandbox.get("argv_prefix"):
        argv = format_argv(sandbox["argv_prefix"], values) + argv
    environment = {
        "AGENT_WORKFLOW_BENCHMARK_RUN_ID": values["run_id"],
        "AGENT_WORKFLOW_BENCHMARK_PAIR_ID": values["pair_id"],
        "AGENT_WORKFLOW_BENCHMARK_ATTEMPT_ID": values["attempt_id"],
        "AGENT_WORKFLOW_BENCHMARK_CASE_ID": values["case_id"],
        "AGENT_WORKFLOW_BENCHMARK_ARM": values["arm"],
        "AGENT_WORKFLOW_BENCHMARK_SLOT": values["slot"],
        "AGENT_WORKFLOW_BENCHMARK_PHASE": values["phase_id"],
        "AGENT_WORKFLOW_BENCHMARK_PROMPT": values["prompt_file"],
        "AGENT_WORKFLOW_BENCHMARK_USAGE_FILE": values["usage_file"],
        "AGENT_WORKFLOW_BENCHMARK_STAGE_DIR": values["stage_dir"],
        "AGENT_WORKFLOW_BENCHMARK_PAIR_NONCE": values["pair_nonce"],
        "AGENT_WORKFLOW_CODEBASE_MEMORY_MODE": str(plan.get("codebase_memory_mode", "none")),
        **{str(key): str(value) for key, value in plan["executor"].get("environment", {}).items()},
    }
    delivery = plan["executor"]["prompt_delivery"]
    prompt_text: str | None = None
    if delivery["source"] == "stdin-prompt-file":
        prompt_text = prompt_file.read_text(encoding="utf-8")
        if delivery.get("append_newline") and not prompt_text.endswith("\n"):
            prompt_text += "\n"
    return argv, environment, phase_dir, prompt_text


def _run_direct_phase_arm(
    plan: Mapping[str, Any], pair: Mapping[str, Any], attempt: Mapping[str, Any],
    arm: Mapping[str, Any], phase: Mapping[str, Any], barrier: threading.Barrier,
    release: dict[str, float],
) -> dict[str, Any]:
    """Execute one benchmark arm headlessly with bounded process evidence."""
    run_dir = Path(plan["coordinator"]["run_dir"])
    argv, environment, phase_dir, prompt_text = _render_command(plan, pair, attempt, arm, phase)
    before_snapshot, before_capture_seconds = _capture_tree_snapshot(
        Path(str(arm["worktree"])), excluded=Path(str(arm["stage_dir"])))
    stdout_path, stderr_path = phase_dir / "stdout.log", phase_dir / "stderr.log"
    barrier.wait()
    actual_start_monotonic = time.monotonic()
    actual_start_utc = utc_now()
    start_offset = round(actual_start_monotonic - release["monotonic"], 9)
    append_event(
        run_dir, event_type="phase_started", run_id=str(plan["run_id"]),
        pair_id=str(pair["pair_id"]), arm=str(arm["arm"]), phase_id=str(phase["id"]),
        payload={"slot": arm["slot"], "attempt": attempt["attempt"]},
    )
    credential_names = tuple(
        str(name)
        for name in plan["executor"].get("authentication", {}).get("credential_environment", [])
    )
    allowlist = tuple(dict.fromkeys(
        [str(name) for name in plan["executor"].get("environment_allowlist", [])]
        + list(credential_names)
    ))
    result = run(
        argv,
        cwd=Path(str(arm["worktree"])),
        check=False,
        timeout_seconds=float(phase["timeout_seconds"]),
        max_stdout_bytes=int(plan["executor"]["max_stdout_bytes"]),
        max_stderr_bytes=int(plan["executor"]["max_stderr_bytes"]),
        environment=EnvironmentPolicy(allowlist=allowlist, values=environment),
        input_text=prompt_text,
    )
    process_finished_monotonic = time.monotonic()
    stdout_path.write_text(str(result.stdout), encoding="utf-8")
    stderr_path.write_text(str(result.stderr), encoding="utf-8")
    stdout_text = str(result.stdout)
    usage = load_usage(
        phase_dir / "usage.json", stdout_text,
        currency=plan["executor"].get("currency"),
        price_catalog_id=plan["executor"].get("price_catalog_id"),
        billing=plan["executor"].get("billing"), pricing=plan["executor"].get("pricing"),
    )
    wall = round(time.monotonic() - actual_start_monotonic, 6)
    direct_postprocess_seconds = round(time.monotonic() - process_finished_monotonic, 6)
    direct_active_seconds = float(result.duration_seconds)
    direct_host_overhead_seconds = round(max(0.0, wall - direct_active_seconds), 6)
    prompt_diagnostics = _file_diagnostics(_prompt_for(arm, str(phase["id"])))
    stdout_diagnostics = _file_diagnostics(stdout_path)
    stderr_diagnostics = _file_diagnostics(stderr_path)
    event_diagnostics = _event_diagnostics_from_text(stdout_text)
    if result.timed_out:
        state = "timed_out"
    elif result.returncode == 0:
        state = "completed"
    elif result.error_category in {"not-found", "spawn-error", "cancelled"}:
        state = "infrastructure_failed"
    elif plan["executor"].get("nonzero_classification", "task") == "infrastructure":
        state = "infrastructure_failed"
    else:
        state = "task_failed"
    phase_delta = _phase_delta(pair=pair, arm=arm, phase=phase, before=before_snapshot,
                               before_capture_seconds=before_capture_seconds)
    record = {
        "phase_id": phase["id"], "state": state, "started_at": actual_start_utc,
        "start_offset_seconds": start_offset, "completed_at": utc_now(),
        "phase_wall_seconds": wall, "active_process_seconds": result.duration_seconds,
        "provider_elapsed_seconds": usage["provider_elapsed_seconds"],
        "first_output_latency_seconds": usage["first_output_latency_seconds"],
        "verification_seconds": 0.0, "queue_wait_seconds": 0.0, "human_review_seconds": None,
        "process": result.as_dict(include_output=False), "usage": usage,
        "prompt_sha256": sha256_file(_prompt_for(arm, str(phase["id"]))),
        "stdout_sha256": sha256_file(stdout_path), "stderr_sha256": sha256_file(stderr_path),
        "phase_delta": phase_delta,
        "timing_breakdown": {
            "runner_kind": "direct-executor",
            "executor_active_seconds": direct_active_seconds,
            "benchmark_postprocess_seconds": direct_postprocess_seconds,
            "phase_delta_capture_seconds": phase_delta["capture_seconds"],
            "host_overhead_seconds": direct_host_overhead_seconds,
            "prompt_bytes": prompt_diagnostics["bytes"],
            "prompt_lines": prompt_diagnostics["lines"],
            "stdout_bytes": stdout_diagnostics["bytes"],
            "stdout_lines": stdout_diagnostics["lines"],
            "stderr_bytes": stderr_diagnostics["bytes"],
            "stderr_lines": stderr_diagnostics["lines"],
            "amplification": event_diagnostics,
        },
        "stdout": str(stdout_path), "stderr": str(stderr_path),
        "usage_file": str(phase_dir / "usage.json") if (phase_dir / "usage.json").is_file() else None,
    }
    record["phase_json"] = str(phase_dir / "phase.json")
    atomic_write_json(phase_dir / "phase.json", record)
    append_event(
        run_dir, event_type="phase_terminal", run_id=str(plan["run_id"]),
        pair_id=str(pair["pair_id"]), arm=str(arm["arm"]), phase_id=str(phase["id"]),
        payload={"state": state, "wall_seconds": wall, "returncode": result.returncode, "attempt": attempt["attempt"]},
    )
    return record


def _agent_run_id(
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
    arm: Mapping[str, Any],
    phase: Mapping[str, Any],
) -> str:
    identity = "|".join(
        (
            str(plan["run_id"]),
            str(pair["pair_id"]),
            str(attempt["attempt_id"]),
            str(arm["arm"]),
            str(phase["id"]),
        )
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"b-{digest[:16]}-{_phase_fs_id(str(phase['id']))}"


def _copy_if_present(source: Path, destination: Path) -> None:
    if source.is_file():
        destination.write_bytes(source.read_bytes())
    elif not destination.exists():
        destination.write_text("", encoding="utf-8")


def _file_diagnostics(path: Path) -> dict[str, int]:
    try:
        data = path.read_bytes()
    except OSError:
        return {"bytes": 0, "lines": 0}
    return {"bytes": len(data), "lines": len(data.splitlines())}


def _tree_snapshot(root: Path, *, excluded: Path | None = None) -> dict[str, str]:
    files: dict[str, str] = {}
    for current, directories, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        directories[:] = sorted(name for name in directories
                                if name != ".git" and current_path / name != excluded)
        if current_path == excluded:
            continue
        for name in sorted(names):
            path = Path(current) / name
            if path.is_symlink() or not path.is_file():
                continue
            files[path.relative_to(root).as_posix()] = sha256_file(path)
    return files


def _capture_tree_snapshot(root: Path, *, excluded: Path | None = None) -> tuple[dict[str, str], float]:
    started = time.monotonic()
    snapshot = _tree_snapshot(root, excluded=excluded)
    return snapshot, round(time.monotonic() - started, 6)


def _phase_delta(
    *, pair: Mapping[str, Any], arm: Mapping[str, Any], phase: Mapping[str, Any],
    before: Mapping[str, str], before_capture_seconds: float,
) -> dict[str, Any]:
    started = time.monotonic()
    root = Path(str(arm["worktree"]))
    after = _tree_snapshot(root, excluded=Path(str(arm["stage_dir"])))
    paths = sorted(set(before) | set(after))
    changes = [
        {"path": path, "before_sha256": before.get(path), "after_sha256": after.get(path)}
        for path in paths if before.get(path) != after.get(path)
    ]
    value = {
        "schema": BENCHMARK_PHASE_DELTA_SCHEMA,
        "phase_id": str(phase["id"]),
        "arm": str(arm["arm"]),
        "base_revision": str(pair["base_revision"]),
        "before_file_count": len(before),
        "after_file_count": len(after),
        "changed_file_count": len(changes),
        "changes": changes,
        "capture_seconds": round(before_capture_seconds + time.monotonic() - started, 6),
        "interpretation": "observed filesystem delta for this phase; not a quality score or causal attribution",
    }
    validate_value(value, BENCHMARK_PHASE_DELTA_SCHEMA, f"phase delta {phase['id']}")
    path = _phase_dir(arm, str(phase["id"])) / "phase-delta.json"
    atomic_write_json(path, value)
    return {"path": str(path), "sha256": sha256_file(path), "changed_file_count": len(changes),
            "capture_seconds": value["capture_seconds"]}


def _event_diagnostics_from_text(text: str) -> dict[str, int | None]:
    """Count provider-exposed model turns and completed tool/command items."""
    turns: set[str] = set()
    anonymous_turns = 0
    tools: set[str] = set()
    anonymous_tools = 0
    commands: set[str] = set()
    anonymous_commands = 0
    event_count = 0
    for sequence, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_count += 1
        event_type = str(event.get("type", ""))
        if event_type == "turn.completed":
            identity = event.get("turn_id", event.get("id"))
            if isinstance(identity, (str, int)) and not isinstance(identity, bool):
                turns.add(str(identity))
            else:
                anonymous_turns += 1
        item = event.get("item")
        if (
            not isinstance(item, dict)
            or event_type not in {"item.completed", "tool.completed", "command.completed"}
        ):
            continue
        item_type = str(item.get("type", ""))
        identity = item.get("id", event.get("item_id", event.get("id")))
        identity_text = (
            str(identity)
            if isinstance(identity, (str, int)) and not isinstance(identity, bool)
            else f"anonymous-{sequence}"
        )
        if item_type in {"command_execution", "tool_call", "function_call", "mcp_tool_call", "web_search"}:
            if identity_text.startswith("anonymous-"):
                anonymous_tools += 1
            else:
                tools.add(identity_text)
        if item_type == "command_execution":
            if identity_text.startswith("anonymous-"):
                anonymous_commands += 1
            else:
                commands.add(identity_text)
    turn_count = len(turns) + anonymous_turns
    tool_count = len(tools) + anonymous_tools
    command_count = len(commands) + anonymous_commands
    return {
        "provider_event_count": event_count,
        "model_turn_count": turn_count or None,
        "tool_call_count": tool_count or None,
        "command_execution_count": command_count or None,
    }


def _executor_context_diagnostics(run_root: Path) -> dict[str, Any] | None:
    path = run_root / "executor-context.json"
    if not path.is_file():
        return None
    try:
        value = read_object(path)
    except (OSError, WorkflowError, ValueError):
        return None
    runtime = value.get("runtime") if isinstance(value.get("runtime"), dict) else {}
    measurements = value.get("measurements") if isinstance(value.get("measurements"), dict) else {}
    launch = measurements.get("launch_prompt") if isinstance(measurements.get("launch_prompt"), dict) else {}
    injected = measurements.get("injected_context") if isinstance(measurements.get("injected_context"), dict) else {}
    card = measurements.get("command_card") if isinstance(measurements.get("command_card"), dict) else {}
    return {
        "context_id": value.get("context_id"),
        "projection_sha256": value.get("projection_sha256"),
        "launch_prompt_bytes": launch.get("bytes"),
        "launch_prompt_estimated_tokens": launch.get("estimated_tokens"),
        "injected_context_bytes": injected.get("bytes"),
        "injected_context_estimated_tokens": injected.get("estimated_tokens"),
        "command_card_bytes": card.get("bytes"),
        "model_turn_count": runtime.get("model_turn_count"),
        "tool_call_count": runtime.get("tool_call_count"),
        "command_execution_count": runtime.get("command_execution_count"),
        "tool_call_types": runtime.get("tool_call_types"),
        "command_families": runtime.get("command_families"),
        "protocol_command_counts": runtime.get("protocol_command_counts"),
        "message_kind_counts": runtime.get("message_kind_counts"),
        "acceptance_command_executions": runtime.get("acceptance_command_executions"),
        "verification_cache_hits": runtime.get("verification_cache_hits"),
        "verification_cache_misses": runtime.get("verification_cache_misses"),
        "finish_invocations": runtime.get("finish_invocations"),
        "finish_incomplete_invocations": runtime.get("finish_incomplete_invocations"),
        "finish_outcomes": runtime.get("finish_outcomes"),
        "input_tokens_per_turn": runtime.get("input_tokens_per_turn"),
        "cached_input_tokens_per_turn": runtime.get("cached_input_tokens_per_turn"),
        "cached_input_ratio": runtime.get("cached_input_ratio"),
    }


def _provider_diagnostics(run_root: Path) -> dict[str, Any]:
    path = run_root / "provider-evidence.json"
    if not path.is_file():
        return {
            "provider_event_bytes": None,
            "provider_usage_event_count": None,
            "provider_malformed_event_count": None,
            "provider_capture_complete": None,
            "provider_stream_format": None,
        }
    try:
        value = read_object(path)
    except (OSError, WorkflowError, ValueError):
        return {
            "provider_event_bytes": None,
            "provider_usage_event_count": None,
            "provider_malformed_event_count": None,
            "provider_capture_complete": None,
            "provider_stream_format": None,
        }
    return {
        "provider_event_bytes": value.get("raw_event_bytes"),
        "provider_usage_event_count": value.get("classified_usage_count"),
        "provider_malformed_event_count": value.get("malformed_event_count"),
        "provider_capture_complete": value.get("capture_complete"),
        "provider_stream_format": value.get("stream_format"),
    }


def _agent_workflow_usage(
    metrics_path: Path,
    *,
    billing: Mapping[str, Any],
    pricing: Mapping[str, Any] | None,
    currency: str | None,
    price_catalog_id: str | None,
) -> tuple[dict[str, Any], float | None]:
    if not metrics_path.is_file():
        return (
            normalize_usage(
                {},
                currency=currency,
                price_catalog_id=price_catalog_id,
                billing=billing,
                pricing=pricing,
                source="agent-workflow-metrics-unavailable",
            ),
            None,
        )
    try:
        value = json.loads(metrics_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        value = {}
    stages = value.get("stages") if isinstance(value, dict) else None
    total = next(
        (
            item
            for item in stages or []
            if isinstance(item, dict) and item.get("stage") == "total"
        ),
        {},
    )
    verification = next(
        (
            item
            for item in stages or []
            if isinstance(item, dict) and item.get("stage") == "verification"
        ),
        {},
    )
    normalized = normalize_usage(
        {
            **(total if isinstance(total, dict) else {}),
            "provider_elapsed_seconds": (
                total.get("elapsed_seconds") if isinstance(total, dict) else None
            ),
        },
        currency=currency,
        price_catalog_id=price_catalog_id,
        billing=billing,
        pricing=pricing,
        source="agent-workflow-execution-metrics",
    )
    verification_seconds = (
        verification.get("elapsed_seconds") if isinstance(verification, dict) else None
    )
    return normalized, (
        float(verification_seconds)
        if isinstance(verification_seconds, (int, float))
        and not isinstance(verification_seconds, bool)
        else None
    )


def _bm5_treatment(plan: Mapping[str, Any], arm: Mapping[str, Any]) -> bool:
    treatment = plan.get("treatments", {}).get(str(arm["arm"]), {})
    return str(treatment.get("treatment_id")) == "agent-workflow-bm5/v1"


def _bm5_acceptance_commands(phase_id: str) -> list[dict[str, Any]]:
    if phase_id == "analyze-plan":
        return [
            {
                "id": "plan-present",
                "argv": [
                    "python",
                    "-c",
                    (
                        "from pathlib import Path; "
                        "p=Path('BENCHMARK_PLAN.md'); "
                        "raise SystemExit(0 if p.is_file() and p.stat().st_size > 0 else 1)"
                    ),
                ],
                "cwd": ".",
                "timeout_seconds": 30,
                "result_format": "exit-code",
                "junit_path": None,
            }
        ]
    return [
        {
            "id": "public-regression",
            "argv": ["python", "-m", "unittest", "discover", "-s", "tests/public", "-v"],
            "cwd": ".",
            "timeout_seconds": 180,
            "result_format": "exit-code",
            "junit_path": None,
        }
    ]


def _write_bm5_evaluation_plan(
    *,
    phase_dir: Path,
    agent_run_id: str,
    phase: Mapping[str, Any],
    pair: Mapping[str, Any],
) -> Path:
    path = phase_dir / "evaluation-plan.json"
    atomic_write_json(
        path,
        {
            "schema": "agent-workflow/evaluation-plan/v1",
            "dataset_split": "development",
            "task_ids": [agent_run_id],
            "repetitions": 1,
            "timeout_seconds": int(phase["timeout_seconds"]),
            "scorers": ["acceptance_commands"],
            "acceptance_commands": _bm5_acceptance_commands(str(phase["id"])),
            "scope": dict(pair["allowed_scope"]),
            "sandbox": "docker",
        },
    )
    return path


def _bm5_verify_skip_decision(
    plan: Mapping[str, Any],
    arm: Mapping[str, Any],
    phase: Mapping[str, Any],
) -> dict[str, Any]:
    """Decide whether BM5 can omit the verify/repair model invocation.

    The decision is based on deterministic acceptance evidence produced by the
    implementation Agent Run, not the benchmark phase's coarse terminal state.
    A worker process can be classified task_failed after publishing a valid
    completion handoff; that must not force a redundant model phase when every
    declared implementation acceptance command is already green.
    """
    if not _bm5_treatment(plan, arm) or str(phase["id"]) != "verify-repair":
        return {
            "applicable": False,
            "skip": False,
            "reason": "not a BM5 verify/repair phase",
            "acceptance_command_ids": [],
        }

    implement_dir = _phase_dir(arm, "implement")
    evaluation_path = implement_dir / "evaluation-plan.json"
    run_ref_path = implement_dir / "agent-workflow-run.json"
    if not evaluation_path.is_file():
        return {
            "applicable": True,
            "skip": False,
            "reason": "implementation evaluation plan is missing",
            "acceptance_command_ids": [],
        }
    if not run_ref_path.is_file():
        return {
            "applicable": True,
            "skip": False,
            "reason": "implementation Agent-Workflow run reference is missing",
            "acceptance_command_ids": [],
        }

    try:
        evaluation = read_object(evaluation_path)
        run_ref = read_object(run_ref_path)
    except (OSError, WorkflowError, ValueError) as exc:
        return {
            "applicable": True,
            "skip": False,
            "reason": f"implementation acceptance evidence is unreadable: {exc}",
            "acceptance_command_ids": [],
        }

    acceptance = [
        item for item in evaluation.get("acceptance_commands", [])
        if isinstance(item, dict) and isinstance(item.get("argv"), list)
    ]
    ids = [str(item.get("id") or "unnamed") for item in acceptance]
    if not acceptance:
        return {
            "applicable": True,
            "skip": False,
            "reason": "implementation has no declared deterministic acceptance commands",
            "acceptance_command_ids": ids,
        }

    run_root = run_ref.get("run_dir")
    if not isinstance(run_root, str) or not run_root:
        return {
            "applicable": True,
            "skip": False,
            "reason": "implementation Agent-Workflow run directory is unavailable",
            "acceptance_command_ids": ids,
        }
    handoff = Path(run_root) / "handoff"
    completion_path = handoff / "completion.json"
    draft_path = handoff / "completion-draft.json"
    evidence_source = None
    evidence_value: dict[str, Any] | None = None

    if completion_path.is_file():
        try:
            completion = read_object(completion_path)
        except (OSError, WorkflowError, ValueError) as exc:
            return {
                "applicable": True,
                "skip": False,
                "reason": f"implementation completion handoff is unreadable: {exc}",
                "acceptance_command_ids": ids,
            }
        if completion.get("result") != "completed":
            return {
                "applicable": True,
                "skip": False,
                "reason": f"implementation completion result is {completion.get('result')!r}",
                "acceptance_command_ids": ids,
            }
        evidence_source = "completion"
        evidence_value = completion
    elif draft_path.is_file():
        try:
            draft = read_object(draft_path)
        except (OSError, WorkflowError, ValueError) as exc:
            return {
                "applicable": True,
                "skip": False,
                "reason": f"implementation completion draft is unreadable: {exc}",
                "acceptance_command_ids": ids,
            }
        evidence_source = "completion-draft"
        evidence_value = draft
    else:
        return {
            "applicable": True,
            "skip": False,
            "reason": "implementation completion/acceptance evidence is missing",
            "acceptance_command_ids": ids,
        }

    observed = [
        item for item in (evidence_value or {}).get("commands", [])
        if isinstance(item, dict)
    ]
    missing_green: list[str] = []
    for spec in acceptance:
        expected_argv = [str(item) for item in spec["argv"]]
        matched = any(
            [str(item) for item in command.get("argv", [])] == expected_argv
            and command.get("exit_code") == 0
            for command in observed
            if isinstance(command.get("argv"), list)
        )
        if not matched:
            missing_green.append(str(spec.get("id") or "unnamed"))

    if missing_green:
        return {
            "applicable": True,
            "skip": False,
            "reason": "implementation completion lacks green declared acceptance evidence: "
            + ", ".join(missing_green),
            "acceptance_command_ids": ids,
        }
    return {
        "applicable": True,
        "skip": True,
        "reason": (
            "implementation " + str(evidence_source)
            + " contains green declared acceptance evidence"
        ),
        "acceptance_command_ids": ids,
        "acceptance_evidence_source": evidence_source,
    }


def _bm5_skipped_phase(
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
    arm: Mapping[str, Any],
    phase: Mapping[str, Any],
    barrier: threading.Barrier,
    release: dict[str, float],
    decision: Mapping[str, Any],
) -> dict[str, Any]:
    stage = Path(str(arm["stage_dir"]))
    before_snapshot, before_capture_seconds = _capture_tree_snapshot(
        Path(str(arm["worktree"])), excluded=Path(str(arm["stage_dir"])))
    phase_dir = _phase_dir(arm, str(phase["id"]))
    phase_dir.mkdir(parents=True, exist_ok=True)
    stdout_path, stderr_path = phase_dir / "stdout.log", phase_dir / "stderr.log"
    skip_reason = str(decision.get("reason") or "implementation acceptance passed")
    stdout_path.write_text(
        "BM5 conditional fast path: " + skip_reason + "; "
        "verify/repair model invocation skipped.\n",
        encoding="utf-8",
    )
    stderr_path.write_text("", encoding="utf-8")
    barrier.wait()
    started_mono = time.monotonic()
    started_at = utc_now()
    offset = round(started_mono - release["monotonic"], 9)
    usage = normalize_usage(
        {},
        currency=plan["executor"].get("currency"),
        price_catalog_id=plan["executor"].get("price_catalog_id"),
        billing=plan["executor"].get("billing", {}),
        pricing=plan["executor"].get("pricing"),
        source="bm5-conditional-verification-skip",
    )
    phase_delta = _phase_delta(pair=pair, arm=arm, phase=phase, before=before_snapshot,
                               before_capture_seconds=before_capture_seconds)
    record = {
        "phase_id": phase["id"],
        "state": "completed",
        "started_at": started_at,
        "start_offset_seconds": offset,
        "completed_at": utc_now(),
        "phase_wall_seconds": 0.0,
        "active_process_seconds": 0.0,
        "provider_elapsed_seconds": None,
        "first_output_latency_seconds": None,
        "verification_seconds": 0.0,
        "queue_wait_seconds": 0.0,
        "human_review_seconds": None,
        "process": {
            "argv": ["agent-workflow", "conditional-verification-skip"],
            "returncode": 0,
            "duration_seconds": 0.0,
            "error_category": "none",
        },
        "usage": usage,
        "prompt_sha256": sha256_file(_prompt_for(arm, str(phase["id"]))),
        "stdout_sha256": sha256_file(stdout_path), "stderr_sha256": sha256_file(stderr_path),
        "phase_delta": phase_delta,
        "timing_breakdown": {
            "runner_kind": "agent-workflow",
            "conditional_model_invocation_skipped": True,
            "conditional_skip_reason": skip_reason,
            "conditional_skip_acceptance_command_ids": list(
                decision.get("acceptance_command_ids") or []
            ),
            "conditional_skip_evidence_source": decision.get(
                "acceptance_evidence_source"
            ),
            "executor_active_seconds": 0.0,
            "host_overhead_seconds": 0.0,
            "phase_delta_capture_seconds": phase_delta["capture_seconds"],
        },
        "stdout": str(stdout_path),
        "stderr": str(stderr_path),
        "usage_file": None,
    }
    record["phase_json"] = str(phase_dir / "phase.json")
    atomic_write_json(phase_dir / "phase.json", record)
    return record


class AgentWorkflowRuntime(Protocol):
    """The Agent-Workflow operations the phase adapter depends on.

    This is the embedding contract. When Agent-Workflow publishes a supported
    execution surface, only the default binding below changes.
    """

    def delegate(self, settings: Settings, **kwargs: Any) -> Any: ...

    def observe(self, settings: Settings, agent_run_id: str) -> Mapping[str, Any]: ...

    def terminate(self, settings: Settings, agent_run_id: str, grace_seconds: int) -> Any: ...

    def run_dir(self, settings: Settings, agent_run_id: str) -> Path: ...

    def paths(self, run_root: Path) -> Any: ...

    def terminal_statuses(self) -> frozenset[str]: ...


class _DefaultAgentWorkflowRuntime:
    """Bind the adapter contract to the current Agent-Workflow modules."""

    def delegate(self, settings: Settings, **kwargs: Any) -> Any:
        return delegate_agent_run(settings, **kwargs)

    def observe(self, settings: Settings, agent_run_id: str) -> Mapping[str, Any]:
        return observe_agent_run(settings, agent_run_id)

    def terminate(self, settings: Settings, agent_run_id: str, grace_seconds: int) -> Any:
        return terminate_agent_run(settings, agent_run_id, grace_seconds)

    def run_dir(self, settings: Settings, agent_run_id: str) -> Path:
        return agent_workflow_run_dir(settings, agent_run_id)

    def paths(self, run_root: Path) -> Any:
        return AgentRunPaths(run_root)

    def terminal_statuses(self) -> frozenset[str]:
        return frozenset(TERMINAL_STATUSES)


_DEFAULT_AGENT_WORKFLOW_RUNTIME = _DefaultAgentWorkflowRuntime()


def _run_agent_workflow_phase_arm(
    settings: Settings,
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
    arm: Mapping[str, Any],
    phase: Mapping[str, Any],
    barrier: threading.Barrier,
    release: dict[str, float],
    *,
    runtime: AgentWorkflowRuntime | None = None,
) -> dict[str, Any]:
    """Execute one treatment through Agent-Workflow's real Agent Run lifecycle."""
    runtime = runtime or _DEFAULT_AGENT_WORKFLOW_RUNTIME
    run_dir = Path(plan["coordinator"]["run_dir"])
    worktree = Path(str(arm["worktree"]))
    stage = Path(str(arm["stage_dir"]))
    prompt_file = _prompt_for(arm, str(phase["id"]))
    phase_dir = _phase_dir(arm, str(phase["id"]))
    phase_dir.mkdir(parents=True, exist_ok=True)
    stdout_path, stderr_path = phase_dir / "stdout.log", phase_dir / "stderr.log"
    before_snapshot, before_capture_seconds = _capture_tree_snapshot(
        worktree, excluded=stage)
    agent_run_id = _agent_run_id(plan, pair, attempt, arm, phase)
    evaluation_path = (
        _write_bm5_evaluation_plan(
            phase_dir=phase_dir,
            agent_run_id=agent_run_id,
            phase=phase,
            pair=pair,
        )
        if _bm5_treatment(plan, arm)
        else None
    )
    treatment = plan.get("treatments", {}).get(str(arm["arm"]), {})
    agent_class = treatment.get("agent_class")
    effort = plan["executor"].get("effort")
    reasoning_effort = str(effort) if effort in {"low", "medium", "high"} else None
    benchmark_executor = str(plan["executor"]["executor"])
    agent_workflow_executor = AGENT_WORKFLOW_EXECUTOR_ALIASES.get(
        benchmark_executor, benchmark_executor
    )

    barrier.wait()
    actual_start_monotonic = time.monotonic()
    actual_start_utc = utc_now()
    start_offset = round(actual_start_monotonic - release["monotonic"], 9)
    append_event(
        run_dir,
        event_type="phase_started",
        run_id=str(plan["run_id"]),
        pair_id=str(pair["pair_id"]),
        arm=str(arm["arm"]),
        phase_id=str(phase["id"]),
        payload={
            "slot": arm["slot"],
            "attempt": attempt["attempt"],
            "runner_kind": "agent-workflow",
            "agent_run_id": agent_run_id,
        },
    )

    delegate_error: str | None = None
    delegate_started_monotonic = time.monotonic()
    try:
        runtime.delegate(
            settings,
            agent_run_id=agent_run_id,
            prompt_path=prompt_file,
            workdir=worktree,
            ticket_id=agent_run_id,
            executor=agent_workflow_executor,
            agent_class=str(agent_class) if agent_class else None,
            model=str(plan["executor"]["model"]),
            reasoning_effort=reasoning_effort,
            allow_dirty=True,
            evaluation_path=evaluation_path,
            worker_mode="headless",
        )
    except WorkflowError as exc:
        delegate_error = str(exc)
    delegate_call_seconds = round(time.monotonic() - delegate_started_monotonic, 6)

    deadline = actual_start_monotonic + float(phase["timeout_seconds"])
    observed: dict[str, Any] = {}
    timed_out = False
    terminal_wait_started_monotonic = time.monotonic()
    if delegate_error is None:
        while True:
            observed = dict(runtime.observe(settings, agent_run_id))
            durable = str(observed.get("status", "unknown"))
            if durable in runtime.terminal_statuses():
                break
            if time.monotonic() >= deadline:
                timed_out = True
                runtime.terminate(settings, agent_run_id, 2)
                observed = dict(runtime.observe(settings, agent_run_id))
                break
            time.sleep(0.25)
    terminal_wait_seconds = round(time.monotonic() - terminal_wait_started_monotonic, 6)

    evidence_collection_started_monotonic = time.monotonic()
    aw_root = runtime.run_dir(settings, agent_run_id)
    paths = runtime.paths(aw_root)
    _copy_if_present(paths.output_log, stdout_path)
    _copy_if_present(paths.executor_stderr, stderr_path)

    metrics_path = aw_root / "execution-metrics.json"
    copied_metrics = phase_dir / "agent-workflow-execution-metrics.json"
    _copy_if_present(metrics_path, copied_metrics)
    usage, verification_seconds = _agent_workflow_usage(
        metrics_path,
        billing=plan["executor"].get("billing", {}),
        pricing=plan["executor"].get("pricing"),
        currency=plan["executor"].get("currency"),
        price_catalog_id=plan["executor"].get("price_catalog_id"),
    )

    terminal_timing_path = aw_root / "terminal-timing.json"
    try:
        terminal_timing = read_object(terminal_timing_path) if terminal_timing_path.is_file() else None
    except (OSError, WorkflowError, ValueError):
        terminal_timing = None

    process_path = aw_root / "process-result.json"
    try:
        process = json.loads(process_path.read_text(encoding="utf-8")) if process_path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        process = {}
    wall = round(time.monotonic() - actual_start_monotonic, 6)
    durable = str(observed.get("status", "failed")) if observed else "failed"
    failure_category = (
        "timeout"
        if timed_out
        else str(observed.get("observed_failure_category") or observed.get("failure_category") or "")
        if observed
        else ""
    )
    if timed_out:
        state = "timed_out"
    elif delegate_error is not None:
        state = "infrastructure_failed"
    elif durable == "completed":
        state = "completed"
    else:
        state = "task_failed"

    returncode = process.get("returncode")
    if not isinstance(returncode, int):
        returncode = 0 if state == "completed" else 124 if timed_out else 1
    active_seconds = process.get("duration_seconds")
    if not isinstance(active_seconds, (int, float)) or isinstance(active_seconds, bool):
        active_seconds = wall

    evidence_collection_seconds = round(time.monotonic() - evidence_collection_started_monotonic, 6)
    host_overhead_seconds = round(max(0.0, wall - float(active_seconds)), 6)
    prompt_diagnostics = _file_diagnostics(prompt_file)
    stdout_diagnostics = _file_diagnostics(stdout_path)
    stderr_diagnostics = _file_diagnostics(stderr_path)
    provider_diagnostics = _provider_diagnostics(aw_root)
    executor_context = _executor_context_diagnostics(aw_root)
    launch_prompt_diagnostics = _file_diagnostics(aw_root / "launch-prompt.md")
    phase_delta = _phase_delta(pair=pair, arm=arm, phase=phase, before=before_snapshot,
                               before_capture_seconds=before_capture_seconds)
    record = {
        "phase_id": phase["id"],
        "state": state,
        "started_at": actual_start_utc,
        "start_offset_seconds": start_offset,
        "completed_at": utc_now(),
        "phase_wall_seconds": wall,
        "active_process_seconds": float(active_seconds),
        "provider_elapsed_seconds": usage["provider_elapsed_seconds"],
        "first_output_latency_seconds": usage["first_output_latency_seconds"],
        "verification_seconds": verification_seconds or 0.0,
        "queue_wait_seconds": 0.0,
        "human_review_seconds": None,
        "process": {
            "argv": ["agent-workflow", "delegate", agent_run_id],
            "returncode": returncode,
            "duration_seconds": float(active_seconds),
            "error_category": (
                "delegate-error"
                if delegate_error is not None
                else failure_category or "none"
            ),
        },
        "usage": usage,
        "prompt_sha256": sha256_file(prompt_file),
        "stdout_sha256": sha256_file(stdout_path), "stderr_sha256": sha256_file(stderr_path),
        "phase_delta": phase_delta,
        "timing_breakdown": {
            "runner_kind": "agent-workflow",
            "delegate_call_seconds": delegate_call_seconds,
            "terminal_wait_seconds": terminal_wait_seconds,
            "benchmark_evidence_collection_seconds": evidence_collection_seconds,
            "phase_delta_capture_seconds": phase_delta["capture_seconds"],
            "executor_active_seconds": float(active_seconds),
            "host_overhead_seconds": host_overhead_seconds,
            "prompt_bytes": prompt_diagnostics["bytes"],
            "prompt_lines": prompt_diagnostics["lines"],
            "stdout_bytes": stdout_diagnostics["bytes"],
            "stdout_lines": stdout_diagnostics["lines"],
            "stderr_bytes": stderr_diagnostics["bytes"],
            "stderr_lines": stderr_diagnostics["lines"],
            "provider_evidence": provider_diagnostics,
            "terminal_pipeline": terminal_timing,
            "agent_workflow_launch_prompt_bytes": launch_prompt_diagnostics["bytes"],
            "agent_workflow_launch_prompt_lines": launch_prompt_diagnostics["lines"],
            "executor_context": executor_context,
        },
        "stdout": str(stdout_path),
        "stderr": str(stderr_path),
        "usage_file": str(copied_metrics) if metrics_path.is_file() else None,
    }
    record["phase_json"] = str(phase_dir / "phase.json")
    atomic_write_json(phase_dir / "phase.json", record)
    atomic_write_json(
        phase_dir / "agent-workflow-run.json",
        {
            "agent_run_id": agent_run_id,
            "run_dir": str(aw_root),
            "status": durable,
            "observed_state": observed.get("observed_state") if observed else None,
            "failure_category": failure_category or None,
            "delegate_error": delegate_error,
            "benchmark_executor": benchmark_executor,
            "agent_workflow_executor": agent_workflow_executor,
            "model": str(plan["executor"]["model"]),
        },
    )
    append_event(
        run_dir,
        event_type="phase_terminal",
        run_id=str(plan["run_id"]),
        pair_id=str(pair["pair_id"]),
        arm=str(arm["arm"]),
        phase_id=str(phase["id"]),
        payload={
            "state": state,
            "wall_seconds": wall,
            "returncode": returncode,
            "attempt": attempt["attempt"],
            "runner_kind": "agent-workflow",
            "agent_run_id": agent_run_id,
        },
    )
    return record


@dataclass(frozen=True)
class PhaseContext:
    """Everything one phase execution needs from the runner."""

    plan: Mapping[str, Any]
    pair: Mapping[str, Any]
    attempt: Mapping[str, Any]
    arm: Mapping[str, Any]
    phase: Mapping[str, Any]
    barrier: threading.Barrier
    release: dict[str, float]
    settings: Settings | None = None


@dataclass(frozen=True)
class PreparedPhase:
    """A phase invocation ready to execute and attribute."""

    adapter: str
    runner_kind: str
    phase_id: str
    arm: str
    attempt: int
    invocation: Callable[[], dict[str, Any]]

    def execute(self) -> dict[str, Any]:
        return self.invocation()


class PhaseAdapter(Protocol):
    """One harness side of a benchmark phase."""

    name: str
    runner_kind: str

    def prepare(self, context: PhaseContext) -> PreparedPhase: ...

    def execute(self, prepared: PreparedPhase) -> dict[str, Any]: ...

    def collect_events(
        self, prepared: PreparedPhase, record: Mapping[str, Any]
    ) -> list[EventDraft]: ...


def _phase_event_drafts(
    prepared: PreparedPhase, record: Mapping[str, Any]
) -> list[EventDraft]:
    usage = record.get("usage") if isinstance(record.get("usage"), Mapping) else None
    started_at = str(record.get("started_at") or "") or None
    completed_at = str(record.get("completed_at") or "") or None
    drafts = [
        EventDraft(
            kind="model_call",
            status=str(record.get("state") or "unknown"),
            started_at=started_at,
            ended_at=completed_at,
            usage=usage,
            stage=prepared.phase_id,
        )
    ]
    stdout_path = Path(str(record.get("stdout") or ""))
    if stdout_path.is_file():
        try:
            text = stdout_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for item in observed_tool_items(text):
            drafts.append(
                EventDraft(
                    kind="tool_call",
                    status="completed",
                    started_at=started_at,
                    tool_name=item["tool_name"],
                )
            )
    phase_json = record.get("phase_json")
    if phase_json and Path(str(phase_json)).is_file():
        drafts.append(
            EventDraft(
                kind="artifact",
                status="completed",
                started_at=completed_at or started_at,
                ended_at=completed_at,
                artifact_refs=(artifact_ref(Path(str(phase_json))),),
            )
        )
    return drafts


class NativePhaseAdapter:
    """Direct-executor (native agent) phase adapter."""

    name = "native"
    runner_kind = "direct-executor"

    def prepare(self, context: PhaseContext) -> PreparedPhase:
        return PreparedPhase(
            adapter=self.name,
            runner_kind=self.runner_kind,
            phase_id=str(context.phase["id"]),
            arm=str(context.arm["arm"]),
            attempt=int(context.attempt["attempt"]),
            invocation=lambda: _run_direct_phase_arm(
                context.plan,
                context.pair,
                context.attempt,
                context.arm,
                context.phase,
                context.barrier,
                context.release,
            ),
        )

    def execute(self, prepared: PreparedPhase) -> dict[str, Any]:
        return prepared.execute()

    def collect_events(
        self, prepared: PreparedPhase, record: Mapping[str, Any]
    ) -> list[EventDraft]:
        return _phase_event_drafts(prepared, record)


class AgentWorkflowPhaseAdapter:
    """Agent-Workflow phase adapter; the runner supplies host settings."""

    name = "agent-workflow"
    runner_kind = "agent-workflow"

    def __init__(self, *, runtime: AgentWorkflowRuntime | None = None) -> None:
        self._runtime = runtime

    def prepare(self, context: PhaseContext) -> PreparedPhase:
        def invoke() -> dict[str, Any]:
            if context.settings is None:
                raise WorkflowError(
                    "agent-workflow benchmark treatment requires host settings"
                )
            return _run_agent_workflow_phase_arm(
                context.settings,
                context.plan,
                context.pair,
                context.attempt,
                context.arm,
                context.phase,
                context.barrier,
                context.release,
                runtime=self._runtime,
            )

        return PreparedPhase(
            adapter=self.name,
            runner_kind=self.runner_kind,
            phase_id=str(context.phase["id"]),
            arm=str(context.arm["arm"]),
            attempt=int(context.attempt["attempt"]),
            invocation=invoke,
        )

    def execute(self, prepared: PreparedPhase) -> dict[str, Any]:
        return prepared.execute()

    def collect_events(
        self, prepared: PreparedPhase, record: Mapping[str, Any]
    ) -> list[EventDraft]:
        return _phase_event_drafts(prepared, record)


_PHASE_ADAPTERS: dict[str, PhaseAdapter] = {
    adapter.runner_kind: adapter
    for adapter in (NativePhaseAdapter(), AgentWorkflowPhaseAdapter())
}


def phase_adapter_for(runner_kind: str) -> PhaseAdapter:
    adapter = _PHASE_ADAPTERS.get(runner_kind)
    if adapter is None:
        raise WorkflowError(f"unsupported benchmark runner kind: {runner_kind}")
    return adapter


def _run_phase_arm(
    settings: Settings | None,
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
    arm: Mapping[str, Any],
    phase: Mapping[str, Any],
    barrier: threading.Barrier,
    release: dict[str, float],
    *,
    recorder: Any | None = None,
    parent_span: Any | None = None,
) -> dict[str, Any]:
    treatment = plan.get("treatments", {}).get(str(arm["arm"]), {})
    runner_kind = str(treatment.get("runner_kind") or "direct-executor")
    adapter = phase_adapter_for(runner_kind)
    prepared = adapter.prepare(
        PhaseContext(
            plan=plan,
            pair=pair,
            attempt=attempt,
            arm=arm,
            phase=phase,
            barrier=barrier,
            release=release,
            settings=settings,
        )
    )
    skip_decision = _bm5_verify_skip_decision(plan, arm, phase)
    if runner_kind == "agent-workflow" and skip_decision["skip"]:
        record = _bm5_skipped_phase(
            plan, pair, attempt, arm, phase, barrier, release, skip_decision
        )
    else:
        record = adapter.execute(prepared)
        if runner_kind == "agent-workflow" and skip_decision["applicable"]:
            breakdown = record.setdefault("timing_breakdown", {})
            breakdown["conditional_model_invocation_skipped"] = False
            breakdown["conditional_skip_reason"] = skip_decision["reason"]
            breakdown["conditional_skip_acceptance_command_ids"] = list(
                skip_decision.get("acceptance_command_ids") or []
            )
            breakdown["conditional_skip_evidence_source"] = skip_decision.get(
                "acceptance_evidence_source"
            )
            atomic_write_json(Path(str(record["phase_json"])), record)
    if recorder is not None:
        record_events(recorder, parent_span, adapter.collect_events(prepared, record))
    return record


