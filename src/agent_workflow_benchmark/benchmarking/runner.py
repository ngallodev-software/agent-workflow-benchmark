from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Mapping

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
from .contracts import (BENCHMARK_ARM_SCHEMA, BENCHMARK_PAIR_SCHEMA,
                        BENCHMARK_PHASE_DELTA_SCHEMA, BENCHMARK_PHASE_REVIEW_SCHEMA,
                        validate_value)
from .events import append_event
from .metrics import aggregate_usage, load_usage, normalize_usage
from .pairing import attempts_for
from ..measurement.attribution import attribution_report, derive_aggregates
from ..measurement.experiment import MeasurementContractError
from ..measurement.recording import (
    EventRecorder,
    EventSpan,
    artifact_ref,
    ensure_reproducibility,
    measurement_dir,
    observed_tool_items,
    read_measurement_event_tree,
)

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


def _pair_fs_id(pair: Mapping[str, Any]) -> str:
    identity = f"{pair['case_id']}|{pair['repetition']}"
    return "p-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:8]


def _pair_state_dir(plan: Mapping[str, Any], pair: Mapping[str, Any]) -> Path:
    return Path(str(plan["coordinator"]["run_dir"])) / "ps" / _pair_fs_id(pair)


def _attempt_state_dir(
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
) -> Path:
    return _pair_state_dir(plan, pair) / f"a{int(attempt['attempt']):02d}"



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


def _phase_review(
    *, plan: Mapping[str, Any], pair: Mapping[str, Any], attempt: Mapping[str, Any],
    phase: Mapping[str, Any], records: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    left, right = records["control_raw"], records["workflow_full"]
    left_usage, right_usage = left.get("usage", {}), right.get("usage", {})
    comparisons = {}
    for key in ("phase_wall_seconds", "active_process_seconds", "verification_seconds"):
        lvalue, rvalue = left.get(key), right.get(key)
        comparisons[key] = {
            "control": lvalue, "agent_workflow": rvalue,
            "delta_agent_workflow_minus_control": round(float(rvalue) - float(lvalue), 6)
            if isinstance(lvalue, (int, float)) and not isinstance(lvalue, bool)
            and isinstance(rvalue, (int, float)) and not isinstance(rvalue, bool) else None,
        }
    for key in ("provider_total_tokens", "input_tokens", "output_tokens", "local_estimated_cost",
                "provider_billed_cost", "subscription_allocated_cost"):
        lvalue, rvalue = left_usage.get(key), right_usage.get(key)
        comparisons.setdefault("usage", {})[key] = {
            "control": lvalue, "agent_workflow": rvalue,
            "delta_agent_workflow_minus_control": round(float(rvalue) - float(lvalue), 6)
            if isinstance(lvalue, (int, float)) and not isinstance(lvalue, bool)
            and isinstance(rvalue, (int, float)) and not isinstance(rvalue, bool) else None,
        }
    left_delta, right_delta = left.get("phase_delta"), right.get("phase_delta")
    value = {
        "schema": BENCHMARK_PHASE_REVIEW_SCHEMA,
        "run_id": plan["run_id"], "pair_id": pair["pair_id"], "attempt_id": attempt["attempt_id"],
        "phase_id": str(phase["id"]), "review_kind": "observational-paired-phase-delta",
        "authority": "advisory; does not affect phase completion, benchmark scores, evaluation, review, or acceptance",
        "arms": {
            "control_raw": {"state": left.get("state"), "phase": left.get("phase_json"),
                            "prompt_sha256": left.get("prompt_sha256"), "delta": left_delta},
            "workflow_full": {"state": right.get("state"), "phase": right.get("phase_json"),
                               "prompt_sha256": right.get("prompt_sha256"), "delta": right_delta,
                               "executor_context": (right.get("timing_breakdown") or {}).get("executor_context")},
        },
        "observed": {
            "prompt_hashes_match": left.get("prompt_sha256") == right.get("prompt_sha256"),
            "changed_file_count": {
                "control": left_delta.get("changed_file_count") if left_delta else None,
                "agent_workflow": right_delta.get("changed_file_count") if right_delta else None,
            },
            "phase_time_seconds": comparisons,
            "phase_delta_capture_seconds": {
                "control": (left_delta or {}).get("capture_seconds"),
                "agent_workflow": (right_delta or {}).get("capture_seconds"),
            },
            "usage": comparisons["usage"],
            "source_path_overlap": sorted(set(item["path"] for item in (left_delta or {}).get("changes", []))
                                           & set(item["path"] for item in (right_delta or {}).get("changes", []))),
            "source_path_difference": sorted(set(item["path"] for item in (left_delta or {}).get("changes", []))
                                              ^ set(item["path"] for item in (right_delta or {}).get("changes", []))),
        },
        "limits": [
            "These paired runs are descriptive; differences do not isolate the causal value of a phase.",
            "Changed paths and hashes do not judge semantic quality; use the phase artifact and required benchmark evaluation for that.",
            "Unavailable usage and runtime fields remain null and are not estimated here.",
        ],
    }
    validate_value(value, BENCHMARK_PHASE_REVIEW_SCHEMA, f"phase review {phase['id']}")
    path = _attempt_state_dir(plan, pair, attempt) / "pr" / f"{_phase_fs_id(str(phase['id']))}.json"
    atomic_write_json(path, value)
    return {"path": str(path), "sha256": sha256_file(path)}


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


def _run_agent_workflow_phase_arm(
    settings: Settings,
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
    arm: Mapping[str, Any],
    phase: Mapping[str, Any],
    barrier: threading.Barrier,
    release: dict[str, float],
) -> dict[str, Any]:
    """Execute one treatment through Agent-Workflow's real Agent Run lifecycle."""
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
        delegate_agent_run(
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
            observed = observe_agent_run(settings, agent_run_id)
            durable = str(observed.get("status", "unknown"))
            if durable in TERMINAL_STATUSES:
                break
            if time.monotonic() >= deadline:
                timed_out = True
                terminate_agent_run(settings, agent_run_id, 2)
                observed = observe_agent_run(settings, agent_run_id)
                break
            time.sleep(0.25)
    terminal_wait_seconds = round(time.monotonic() - terminal_wait_started_monotonic, 6)

    evidence_collection_started_monotonic = time.monotonic()
    aw_root = agent_workflow_run_dir(settings, agent_run_id)
    paths = AgentRunPaths(aw_root)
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


def _run_phase_arm(
    settings: Settings | None,
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
    arm: Mapping[str, Any],
    phase: Mapping[str, Any],
    barrier: threading.Barrier,
    release: dict[str, float],
) -> dict[str, Any]:
    treatment = plan.get("treatments", {}).get(str(arm["arm"]), {})
    runner_kind = str(treatment.get("runner_kind") or "direct-executor")
    skip_decision = _bm5_verify_skip_decision(plan, arm, phase)
    if runner_kind == "agent-workflow" and skip_decision["skip"]:
        return _bm5_skipped_phase(
            plan, pair, attempt, arm, phase, barrier, release, skip_decision
        )
    if runner_kind == "direct-executor":
        return _run_direct_phase_arm(plan, pair, attempt, arm, phase, barrier, release)
    if runner_kind == "agent-workflow":
        if settings is None:
            raise WorkflowError("agent-workflow benchmark treatment requires host settings")
        record = _run_agent_workflow_phase_arm(
            settings, plan, pair, attempt, arm, phase, barrier, release
        )
        if skip_decision["applicable"]:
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
        return record
    raise WorkflowError(f"unsupported benchmark runner kind: {runner_kind}")


def _git_evidence(pair: Mapping[str, Any], arm: Mapping[str, Any]) -> dict[str, Any]:
    worktree, base = Path(arm["worktree"]), str(pair["base_revision"])
    tracked_patch_argv = [
        "git", "-C", str(worktree), "diff",
        "--no-ext-diff", "--no-textconv", "--binary", "--full-index",
        base, "--", ".", ":(exclude).agent-workflow-benchmark",
    ]
    tracked_patch = run(
        tracked_patch_argv,
        check=True,
        max_stdout_bytes=16 * 1024 * 1024,
    )
    diff_names_argv = [
        "git", "-C", str(worktree), "diff",
        "--no-ext-diff", "--no-textconv", "--name-only",
        base, "--", ".", ":(exclude).agent-workflow-benchmark",
    ]
    diff_names = run(diff_names_argv, check=True)
    status_argv = [
        "git", "-C", str(worktree), "status",
        "--porcelain=v1", "--untracked-files=all",
    ]
    status = run(
        status_argv,
        check=True,
        environment=EnvironmentPolicy(
            unsafe_inherit=True,
            git_config_policy="operator",
        ),
    )
    head_argv = ["git", "-C", str(worktree), "rev-parse", "HEAD"]
    head = str(run(head_argv, check=True).stdout).strip()

    status_paths: list[str] = []
    untracked_paths: list[str] = []
    for line in str(status.stdout).splitlines():
        if len(line) < 4:
            continue
        relative = line[3:].strip()
        if " -> " in relative:
            relative = relative.split(" -> ", 1)[1]
        if relative.startswith(".agent-workflow-benchmark/"):
            continue
        status_paths.append(relative)
        if line.startswith("?? "):
            untracked_paths.append(relative)

    diff_paths = [
        line.strip()
        for line in str(diff_names.stdout).splitlines()
        if line.strip() and not line.strip().startswith(".agent-workflow-benchmark/")
    ]

    patch_chunks = [str(tracked_patch.stdout)]
    untracked_patch_argv: list[list[str]] = []
    for relative in sorted(set(untracked_paths)):
        path = worktree / relative
        if not path.is_file():
            continue
        argv = [
            "git", "diff", "--no-index",
            "--no-ext-diff", "--no-textconv", "--binary", "--full-index",
            "--", "/dev/null", relative,
        ]
        result = run(
            argv,
            cwd=worktree,
            check=False,
            max_stdout_bytes=16 * 1024 * 1024,
        )
        if result.returncode not in {0, 1}:
            raise WorkflowError(
                f"failed to capture untracked benchmark patch for {relative}: "
                f"returncode={result.returncode}"
            )
        untracked_patch_argv.append(argv)
        if str(result.stdout):
            patch_chunks.append(str(result.stdout))

    stage = Path(arm["stage_dir"])
    patch_path = stage / "patch.diff"
    patch_text = "".join(
        chunk if chunk.endswith("\n") or not chunk else chunk + "\n"
        for chunk in patch_chunks
    )
    patch_path.write_text(patch_text, encoding="utf-8")
    changed = sorted(set(diff_paths) | set(status_paths))
    evidence = {
        "base_revision": base,
        "head_revision": head,
        "patch_path": str(patch_path),
        "patch_sha256": sha256_file(patch_path),
        "patch_bytes": patch_path.stat().st_size,
        "patch_argv": tracked_patch_argv,
        "untracked_patch_argv": untracked_patch_argv,
        "changed_paths": changed,
        "tracked_changed_paths": sorted(set(diff_paths)),
        "untracked_paths": sorted(set(untracked_paths)),
        "status_sha256": hashlib.sha256(str(status.stdout).encode()).hexdigest(),
        "status_argv": status_argv,
        "diff_names_argv": diff_names_argv,
        "head_argv": head_argv,
    }
    atomic_write_json(stage / "git-evidence.json", evidence)
    return evidence

def _scope_violations(changed: list[str], scope: Mapping[str, Any]) -> list[str]:
    paths = set(str(item) for item in scope.get("writable_paths", []))
    trees = tuple(str(item).rstrip("/") + "/" for item in scope.get("writable_trees", []))
    disposable = tuple(str(item).rstrip("/") + "/" for item in scope.get("disposable_trees", []))
    return sorted(relative for relative in changed if relative not in paths and not any(relative.startswith(tree) for tree in (*trees, *disposable)))


def _finalize_arm(
    plan: Mapping[str, Any], pair: Mapping[str, Any], attempt: Mapping[str, Any],
    arm: Mapping[str, Any], phase_records: list[dict[str, Any]],
) -> dict[str, Any]:
    stage = Path(arm["stage_dir"])
    git = _git_evidence(pair, arm)
    usage = aggregate_usage([item["usage"] for item in phase_records], billing=plan["executor"].get("billing"))
    states = {item["state"] for item in phase_records}
    state = "infrastructure_failed" if "infrastructure_failed" in states else "task_failed" if states & {"timed_out", "task_failed"} else "completed"
    value = {
        "schema": BENCHMARK_ARM_SCHEMA, "run_id": plan["run_id"], "benchmark_id": plan["benchmark_id"],
        "pair_id": pair["pair_id"], "case_id": pair["case_id"], "repetition": pair["repetition"],
        "attempt": attempt["attempt"], "attempt_id": attempt["attempt_id"],
        "arm": arm["arm"], "slot": arm["slot"], "state": state,
        "base_revision": pair["base_revision"], "fixture_sha256": pair["fixture_sha256"],
        "task_prompt_sha256": arm["task_prompt_sha256"], "arm_wrapper_sha256": arm["arm_wrapper_sha256"],
        "constraint_profile_id": arm["profile_id"], "constraint_profile_sha256": arm["constraint_profile_sha256"],
        "effective_prompt_sha256": {item["phase_id"]: item["effective_prompt_sha256"] for item in arm["prompts"]},
        "worktree": arm["worktree"], "stage_dir": arm["stage_dir"], "phases": phase_records,
        "usage": usage, "git_evidence": git,
        "scope_violations": _scope_violations(git["changed_paths"], pair["allowed_scope"]),
        "assistance": "none" if plan["policies"]["human_assistance"] == "unassisted" else "declared",
        "completed_at": utc_now(),
    }
    validate_value(value, BENCHMARK_ARM_SCHEMA, f"benchmark arm {arm['arm']}")
    atomic_write_json(stage / "arm.json", value)
    atomic_write_json(stage / "phases.json", {"phases": phase_records})
    atomic_write_json(stage / "metrics.json", {"usage": usage})
    return value


def _record_artifact(
    recorder: EventRecorder | None,
    parent: EventSpan | None,
    path: Path,
    *,
    task_id: str | None = None,
    agent_id: str | None = None,
    attempt: int | None = None,
) -> None:
    if recorder is None or parent is None or not path.is_file():
        return
    recorder.emit(
        "artifact",
        parent=parent,
        task_id=task_id,
        agent_id=agent_id,
        attempt=attempt,
        started_at=utc_now(),
        ended_at=utc_now(),
        status="completed",
        artifact_refs=[artifact_ref(path)],
    )


def _record_checkpoint(
    recorder: EventRecorder | None,
    parent: EventSpan | None,
    path: Path,
    *,
    task_id: str | None = None,
    attempt: int | None = None,
    status: str = "committed",
) -> None:
    if recorder is None or parent is None or not path.is_file():
        return
    recorder.emit(
        "checkpoint",
        parent=parent,
        task_id=task_id,
        attempt=attempt,
        started_at=utc_now(),
        ended_at=utc_now(),
        status=status,
        artifact_refs=[artifact_ref(path)],
    )


def _record_phase_measurements(
    recorder: EventRecorder | None,
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
    agent_spans: Mapping[str, EventSpan],
    records: Mapping[str, Mapping[str, Any]],
) -> None:
    if recorder is None:
        return
    executor = plan.get("executor") if isinstance(plan.get("executor"), Mapping) else {}
    model = str(executor.get("model") or "") or None
    provider = str(executor.get("provider") or "") or None
    task_id = str(pair["pair_id"])
    attempt_number = int(attempt["attempt"])
    for arm_name, record in records.items():
        agent_span = agent_spans.get(arm_name)
        if agent_span is None:
            continue
        usage = record.get("usage") if isinstance(record.get("usage"), Mapping) else {}
        started_at = str(record.get("started_at") or utc_now())
        completed_at = record.get("completed_at")
        model_span = recorder.span(
            "model_call",
            parent=agent_span,
            task_id=task_id,
            agent_id=arm_name,
            attempt=attempt_number,
            stage=str(record.get("phase_id") or "") or None,
        )
        recorder.record(
            model_span,
            started_at=started_at,
            ended_at=str(completed_at) if completed_at else None,
            status=str(record.get("state") or "unknown"),
            usage=usage,
            model=model,
            provider=provider,
        )
        stdout_path = Path(str(record.get("stdout") or ""))
        if stdout_path.is_file():
            try:
                text = stdout_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            for item in observed_tool_items(text):
                recorder.emit(
                    "tool_call",
                    parent=model_span,
                    task_id=task_id,
                    agent_id=arm_name,
                    attempt=attempt_number,
                    started_at=started_at,
                    status="completed",
                    tool_name=item["tool_name"],
                )
        phase_json = record.get("phase_json")
        if phase_json:
            _record_artifact(
                recorder,
                agent_span,
                Path(str(phase_json)),
                task_id=task_id,
                agent_id=arm_name,
                attempt=attempt_number,
            )


def _record_arm_measurements(
    recorder: EventRecorder | None,
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
    agent_spans: Mapping[str, EventSpan],
    arm_records: Mapping[str, list[dict[str, Any]]],
    arm_values: Mapping[str, Mapping[str, Any]],
) -> None:
    if recorder is None:
        return
    task_id = str(pair["pair_id"])
    attempt_number = int(attempt["attempt"])
    for arm_name, span in agent_spans.items():
        records = arm_records.get(arm_name) or []
        started_at = str(records[0].get("started_at") or utc_now()) if records else utc_now()
        ended_at = str(records[-1].get("completed_at") or utc_now()) if records else utc_now()
        value = arm_values.get(arm_name) or {}
        recorder.record(
            span,
            started_at=started_at,
            ended_at=ended_at,
            status=str(value.get("state") or "unknown"),
        )
        stage_dir = str(value.get("stage_dir") or "")
        if stage_dir:
            _record_artifact(
                recorder,
                span,
                Path(stage_dir) / "arm.json",
                task_id=task_id,
                agent_id=arm_name,
                attempt=attempt_number,
            )
        patch_path = (value.get("git_evidence") or {}).get("patch_path")
        if patch_path:
            _record_artifact(
                recorder,
                span,
                Path(str(patch_path)),
                task_id=task_id,
                agent_id=arm_name,
                attempt=attempt_number,
            )


def _execute_attempt(
    settings: Settings | None,
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    attempt: Mapping[str, Any],
    *,
    recorder: EventRecorder | None = None,
    task_span: EventSpan | None = None,
) -> dict[str, Any]:
    run_dir = Path(plan["coordinator"]["run_dir"])
    started = time.monotonic()
    records: dict[str, list[dict[str, Any]]] = {"control_raw": [], "workflow_full": []}
    agent_spans = (
        {
            name: recorder.span(
                "agent",
                parent=task_span,
                task_id=str(pair["pair_id"]),
                agent_id=name,
                attempt=int(attempt["attempt"]),
            )
            for name in ("control_raw", "workflow_full")
        }
        if recorder is not None
        else {}
    )
    start_skews: list[float] = []
    infrastructure_failure = False
    for phase in plan["phases"]:
        if infrastructure_failure:
            break
        release: dict[str, float] = {}
        barrier = threading.Barrier(2, action=lambda: release.__setitem__("monotonic", time.monotonic()))
        starts: dict[str, float] = {}
        def invoke(arm_name: str) -> dict[str, Any]:
            result = _run_phase_arm(settings, plan, pair, attempt, attempt["arms"][arm_name], phase, barrier, release)
            starts[arm_name] = float(result["start_offset_seconds"])
            return result
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = {name: pool.submit(invoke, name) for name in ("control_raw", "workflow_full")}
            for name, future in futures.items():
                record = future.result()
                records[name].append(record)
                infrastructure_failure = infrastructure_failure or record["state"] == "infrastructure_failed"
        if len(starts) == 2:
            start_skews.append(abs(starts["control_raw"] - starts["workflow_full"]))
        _record_phase_measurements(
            recorder,
            plan,
            pair,
            attempt,
            agent_spans,
            {name: values[-1] for name, values in records.items() if values},
        )
    phase_review_refs = []
    for index, phase in enumerate(plan["phases"]):
        paired = {name: values[index] for name, values in records.items() if len(values) > index}
        if set(paired) != {"control_raw", "workflow_full"}:
            continue
        receipt = _phase_review(plan=plan, pair=pair, attempt=attempt, phase=phase, records=paired)
        for record in paired.values():
            record["phase_review"] = receipt
            atomic_write_json(Path(str(record["phase_json"])), record)
        phase_review_refs.append({"phase_id": phase["id"], **receipt})
        if recorder is not None and task_span is not None:
            recorder.emit(
                "evaluation",
                parent=task_span,
                task_id=str(pair["pair_id"]),
                attempt=int(attempt["attempt"]),
                started_at=utc_now(),
                ended_at=utc_now(),
                status="completed",
                artifact_refs=[artifact_ref(Path(str(receipt["path"])))],
            )
    arm_values = {name: _finalize_arm(plan, pair, attempt, attempt["arms"][name], records[name]) for name in ("control_raw", "workflow_full")}
    _record_arm_measurements(recorder, pair, attempt, agent_spans, records, arm_values)
    arm_walls = {name: round(sum(item["phase_wall_seconds"] for item in values), 6) for name, values in records.items()}
    state = "infrastructure_failed" if infrastructure_failure else "terminal"
    attempt_dir = _attempt_state_dir(plan, pair, attempt)
    attempt_dir.mkdir(parents=True, exist_ok=True)
    value = {
        "attempt": attempt["attempt"], "attempt_id": attempt["attempt_id"], "state": state,
        "pair_nonce_sha256": hashlib.sha256(str(attempt["pair_nonce"]).encode()).hexdigest(),
        "pair_wall_seconds": round(time.monotonic() - started, 6),
        "pair_start_skew_seconds": round(max(start_skews, default=0.0), 6),
        "pair_sum_arm_wall_seconds": round(sum(arm_walls.values()), 6),
        "pair_critical_path_seconds": round(max(arm_walls.values(), default=0.0), 6),
        "phase_reviews": phase_review_refs,
        "arms": {name: str(Path(value["stage_dir"]) / "arm.json") for name, value in arm_values.items()},
        "completed_at": utc_now(),
    }
    attempt_path = attempt_dir / "attempt.json"
    atomic_write_json(attempt_path, value)
    _record_checkpoint(
        recorder,
        task_span,
        attempt_path,
        task_id=str(pair["pair_id"]),
        attempt=int(attempt["attempt"]),
        status=str(state),
    )
    return {**value, "evidence": str(attempt_path)}


def execute_pair(
    settings: Settings | None,
    plan: Mapping[str, Any],
    pair: Mapping[str, Any],
    *,
    recorder: EventRecorder | None = None,
    parent_span: EventSpan | None = None,
) -> dict[str, Any]:
    run_dir = Path(plan["coordinator"]["run_dir"])
    pair_started = time.monotonic()
    pair_started_at = utc_now()
    task_span = (
        recorder.span("task", parent=parent_span, task_id=str(pair["pair_id"]))
        if recorder is not None
        else None
    )
    append_event(run_dir, event_type="pair_started", run_id=str(plan["run_id"]), pair_id=str(pair["pair_id"]))
    attempt_results: list[dict[str, Any]] = []
    selected: dict[str, Any] | None = None
    for attempt in attempts_for(pair):
        result = _execute_attempt(
            settings, plan, pair, attempt, recorder=recorder, task_span=task_span
        )
        attempt_results.append(result)
        selected = result
        if result["state"] != "infrastructure_failed":
            break
        append_event(run_dir, event_type="pair_retry", run_id=str(plan["run_id"]), pair_id=str(pair["pair_id"]), payload={"attempt": attempt["attempt"]})
        if recorder is not None and task_span is not None:
            recorder.emit(
                "retry",
                parent=task_span,
                task_id=str(pair["pair_id"]),
                attempt=int(attempt["attempt"]),
                started_at=utc_now(),
                ended_at=utc_now(),
                status="retried",
                error_class="infrastructure_failed",
            )
    assert selected is not None
    pair_state = "infrastructure_failed" if selected["state"] == "infrastructure_failed" else "terminal"
    evidence = [{"attempt": item["attempt"], "attempt_id": item["attempt_id"], "state": item["state"], "evidence": item["evidence"]} for item in attempt_results]
    value = {
        "schema": BENCHMARK_PAIR_SCHEMA, "run_id": plan["run_id"], "benchmark_id": plan["benchmark_id"],
        "pair_id": pair["pair_id"], "case_id": pair["case_id"], "repetition": pair["repetition"],
        "state": pair_state, "base_revision": pair["base_revision"], "fixture_sha256": pair["fixture_sha256"],
        "task_prompt_sha256": pair["task_prompt_sha256"], "input_bundle_sha256": pair["input_bundle_sha256"],
        "environment_sha256": pair["environment_sha256"], "tool_policy_sha256": pair["tool_policy_sha256"],
        "resource_policy_sha256": pair["resource_policy_sha256"], "pair_nonce_sha256": selected["pair_nonce_sha256"],
        "pair_wall_seconds": round(time.monotonic() - pair_started, 6),
        "pair_start_skew_seconds": selected["pair_start_skew_seconds"],
        "pair_sum_arm_wall_seconds": selected["pair_sum_arm_wall_seconds"],
        "pair_critical_path_seconds": selected["pair_critical_path_seconds"],
        "selected_attempt": selected["attempt"], "infrastructure_retry_count": max(0, len(attempt_results) - 1),
        "attempts": evidence, "arms": selected["arms"], "completed_at": utc_now(),
    }
    validate_value(value, BENCHMARK_PAIR_SCHEMA, f"benchmark pair {pair['pair_id']}")
    pair_state_dir = _pair_state_dir(plan, pair)
    pair_state_dir.mkdir(parents=True, exist_ok=True)
    pair_path = pair_state_dir / "pair.json"
    atomic_write_json(pair_path, value)
    append_event(run_dir, event_type="pair_terminal", run_id=str(plan["run_id"]), pair_id=str(pair["pair_id"]), payload={"state": pair_state, "wall_seconds": value["pair_wall_seconds"], "selected_attempt": selected["attempt"]})
    if recorder is not None and task_span is not None:
        recorder.record(
            task_span,
            started_at=pair_started_at,
            ended_at=utc_now(),
            status="completed" if pair_state == "terminal" else pair_state,
        )
        _record_checkpoint(
            recorder,
            task_span,
            pair_path,
            task_id=str(pair["pair_id"]),
            status=pair_state,
        )
    return value


def _write_measurement_reports(run_dir: Path, recorder: EventRecorder) -> None:
    try:
        events = read_measurement_event_tree(run_dir)
        scope = "run"
    except MeasurementContractError:
        events = recorder.session_events()
        scope = "session"
    directory = measurement_dir(run_dir)
    atomic_write_json(directory / "aggregates.json", derive_aggregates(events))
    atomic_write_json(directory / "attribution.json", attribution_report(events, scope=scope))


def execute_run(plan_path: Path, *, settings: Settings | None = None) -> dict[str, Any]:
    resolved_plan = plan_path.resolve()
    plan = read_object(resolved_plan)
    run_dir = Path(plan["coordinator"]["run_dir"])
    reproducibility = ensure_reproducibility(
        run_dir, plan, plan_sha256=sha256_file(resolved_plan)
    )
    recorder = EventRecorder(
        run_dir,
        experiment_id=str(reproducibility["experiment_id"]),
        run_id=str(plan["run_id"]),
    )
    run_span = recorder.span("run")
    run_started_at = utc_now()
    state_path = run_dir / "run.json"
    state = read_object(state_path)
    if state["state"] in {"executed", "awaiting_human_review", "completed"}:
        return state
    state.update(
        state="running",
        started_at=state.get("started_at") or utc_now(),
        updated_at=utc_now(),
    )
    atomic_write_json(state_path, state)
    append_event(run_dir, event_type="run_started", run_id=str(plan["run_id"]))
    recorder.emit(
        "state_transition",
        parent=run_span,
        started_at=run_started_at,
        ended_at=utc_now(),
        status="running",
    )
    started = time.monotonic()
    pair_results: list[dict[str, Any]] = []
    try:
        for pair in plan["pairs"]:
            existing = _pair_state_dir(plan, pair) / "pair.json"
            pair_results.append(
                read_object(existing)
                if existing.is_file()
                else execute_pair(settings, plan, pair, recorder=recorder, parent_span=run_span)
            )
            state["pairs_terminal"] = len(pair_results)
            state["updated_at"] = utc_now()
            atomic_write_json(state_path, state)
        state.update(state="executed", updated_at=utc_now(), executed_at=utc_now(), benchmark_execution_wall_seconds=round(time.monotonic() - started, 6), pairs_terminal=len(pair_results))
        atomic_write_json(state_path, state)
        append_event(run_dir, event_type="run_executed", run_id=str(plan["run_id"]), payload={"pairs": len(pair_results)})
        recorder.record(
            run_span,
            started_at=run_started_at,
            ended_at=utc_now(),
            status="completed",
        )
        recorder.validate_session()
        _write_measurement_reports(run_dir, recorder)
        return state
    except Exception as exc:
        state.update(state="failed", updated_at=utc_now(), error=str(exc))
        atomic_write_json(state_path, state)
        append_event(run_dir, event_type="run_failed", run_id=str(plan["run_id"]), payload={"error": str(exc)})
        recorder.record(
            run_span,
            started_at=run_started_at,
            ended_at=utc_now(),
            status="failed",
            error_class=type(exc).__name__,
        )
        raise
