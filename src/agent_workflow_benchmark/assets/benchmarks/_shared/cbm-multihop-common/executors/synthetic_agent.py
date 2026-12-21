from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worktree", type=Path, required=True)
    parser.add_argument("--prompt", type=Path, required=True)
    parser.add_argument("--phase", required=True)
    parser.add_argument("--usage", type=Path, required=True)
    args = parser.parse_args()
    arm = os.environ.get("AGENT_WORKFLOW_BENCHMARK_ARM", "control_raw")
    suite = Path(__file__).resolve().parent.parent
    started = time.monotonic()
    if args.phase == "plan":
        plan = args.worktree / "BENCHMARK_PLAN.md"
        if arm == "workflow_full":
            plan.write_text(
                "# Synthetic workflow plan\n\n"
                "Trail A crosses src/main.c, src/operations/registry.c, "
                "src/operations/mutation.c, src/operations/operation.h and "
                "src/daemon/application.c. Trail B crosses "
                "src/operations/index_supervisor.c, src/daemon/runtime.h and "
                "src/daemon/daemon.h. Trail C crosses src/main.c, "
                "src/daemon/project_lock.c, src/foundation/lock_registry.c and "
                "src/foundation/private_file_lock.h. Verify every citation with "
                "`python3 check_retrieval_report.py RETRIEVAL_REPORT.json` and keep "
                "the target snapshot unchanged.\n",
                encoding="utf-8",
            )
        else:
            plan.write_text(
                "# Synthetic control plan\n\n"
                "Trail A: index command dispatch. Trail B: payload ceiling. "
                "Trail C: lock contention. Check citations with "
                "check_retrieval_report.py.\n",
                encoding="utf-8",
            )
    elif args.phase == "retrieve":
        shutil.copy2(
            suite / "executors" / "solutions" / "workflow" / "RETRIEVAL_REPORT.json",
            args.worktree / "RETRIEVAL_REPORT.json",
        )
    else:
        print(f"unknown phase: {args.phase}", file=sys.stderr)
        return 2
    phase_factor = {"plan": 1, "retrieve": 3}.get(args.phase, 1)
    workflow_factor = 1.45 if arm == "workflow_full" else 1.0
    input_tokens = int(550 * phase_factor * workflow_factor)
    output_tokens = int(180 * phase_factor * workflow_factor)
    elapsed = round(time.monotonic() - started, 6)
    args.usage.parent.mkdir(parents=True, exist_ok=True)
    args.usage.write_text(
        json.dumps(
            {
                "input_tokens": input_tokens,
                "cached_input_tokens": 0,
                "cache_write_input_tokens": 0,
                "output_tokens": output_tokens,
                "reasoning_output_tokens": int(output_tokens * 0.25),
                "provider_total_tokens": input_tokens + output_tokens,
                "retry_count": 0,
                "provider_billed_cost": round((input_tokens * 0.000002) + (output_tokens * 0.000006), 8),
                "local_estimated_cost": round((input_tokens * 0.000002) + (output_tokens * 0.000006), 8),
                "currency": "USD",
                "price_catalog_id": "synthetic-fixed-v1",
                "provider_elapsed_seconds": elapsed,
                "first_output_latency_seconds": min(elapsed, 0.01),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"phase": args.phase, "arm": arm, "state": "completed"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
