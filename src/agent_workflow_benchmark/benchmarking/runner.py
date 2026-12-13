from __future__ import annotations

import concurrent.futures
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from agent_workflow.config import Settings
from agent_workflow.errors import WorkflowError
from agent_workflow.process import EnvironmentPolicy, run
from agent_workflow.util import atomic_write_json, sha256_file, utc_now
from .common import read_object
from .contracts import (BENCHMARK_ARM_SCHEMA, BENCHMARK_PAIR_SCHEMA,
                        BENCHMARK_PHASE_REVIEW_SCHEMA, validate_value)
from .events import append_event
from .metrics import aggregate_usage
from .pairing import attempts_for
from .phase_adapters import _phase_fs_id, _run_phase_arm
from ..measurement.attribution import attribution_report, derive_aggregates, verify_reports
from ..measurement.experiment import MeasurementContractError
from ..measurement.recording import (
    EventRecorder,
    EventSpan,
    artifact_ref,
    ensure_reproducibility,
    measurement_dir,
    read_measurement_event_tree,
)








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
























def _benchmark_owned_paths(worktree: Path, stage: Path) -> tuple[str, ...]:
    owned = [".agent-workflow-benchmark"]
    try:
        relative = stage.resolve().relative_to(worktree.resolve()).as_posix()
    except ValueError:
        relative = None
    if relative and relative not in owned:
        owned.append(relative)
    return tuple(owned)


def _is_benchmark_owned(relative: str, owned: tuple[str, ...]) -> bool:
    return any(relative == item or relative.startswith(item + "/") for item in owned)


def _git_evidence(pair: Mapping[str, Any], arm: Mapping[str, Any]) -> dict[str, Any]:
    worktree, base = Path(arm["worktree"]), str(pair["base_revision"])
    stage = Path(arm["stage_dir"])
    owned = _benchmark_owned_paths(worktree, stage)
    excludes = [f":(exclude){item}" for item in owned]
    tracked_patch_argv = [
        "git", "-C", str(worktree), "diff",
        "--no-ext-diff", "--no-textconv", "--binary", "--full-index",
        base, "--", ".", *excludes,
    ]
    tracked_patch = run(
        tracked_patch_argv,
        check=True,
        max_stdout_bytes=16 * 1024 * 1024,
    )
    diff_names_argv = [
        "git", "-C", str(worktree), "diff",
        "--no-ext-diff", "--no-textconv", "--name-only",
        base, "--", ".", *excludes,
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
        if _is_benchmark_owned(relative, owned):
            continue
        status_paths.append(relative)
        if line.startswith("?? "):
            untracked_paths.append(relative)

    diff_paths = [
        line.strip()
        for line in str(diff_names.stdout).splitlines()
        if line.strip() and not _is_benchmark_owned(line.strip(), owned)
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
            result = _run_phase_arm(
                settings,
                plan,
                pair,
                attempt,
                attempt["arms"][arm_name],
                phase,
                barrier,
                release,
                recorder=recorder,
                parent_span=agent_spans.get(arm_name),
            )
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
    atomic_write_json(directory / "instrumentation.json", recorder.instrumentation())
    if scope == "run":
        verification = verify_reports(run_dir)
        if not verification["valid"]:
            raise MeasurementContractError(
                "measurement reports do not recompute from the event tree: "
                + json.dumps(verification, sort_keys=True)
            )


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
