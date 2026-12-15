# ADR-0002 — Visual capture gates eligibility only when a benchmark scores visual evidence

- **Status:** Accepted
- **Date:** 2026-12-13
- **Context:** MDF-1 pilot follow-up (`MDF-001`)
- **Implementation:** `benchmarking/scoring.py` (`visual_capture_required`)

## Context

Every MDF-1 pilot pair was machine-ineligible. In all 18 pairs the required
`visual_capture` guardrail failed, including P5 and P6, whose deliverable has no
UI and whose scoring contracts consume no visual evidence. A required guardrail
that cannot affect any score turns a complete pair into an invalid one for no
measurement reason.

The benchmark specification's `eligibility.required_guardrails` list is an
explicit declaration, but it is written per suite and is easy to carry over from
a UI benchmark to a non-UI one. The scoring contract is the authority on
whether any score actually depends on visual evidence: a check that consumes
capture references evidence as `visual:<producer>`.

## Decision

`visual_capture` is required for eligibility only when **both**:

1. it is declared in `eligibility.required_guardrails`, and
2. the benchmark's scoring contract consumes at least one `visual:` evidence
   reference.

If no scoring contract exists (legacy `benchmark-spec/v1` suites), the declared
list remains authoritative because there is no machine-readable statement of
what the evaluator consumes.

Consequences of the rule:

- A missing capture is still recorded as `visual_capture: fail`; it is only
  marked `required: false`. Nothing is silently passed. The detail records that
  the scoring contract consumes no visual evidence.
- Publication eligibility likewise requires a publication-verified visual
  runtime only when the visual guardrail is required.
- A benchmark that scores visual evidence cannot become eligible without a
  capture, even if its declaration is lost: the contract keeps the guardrail
  required.
- A benchmark may still declare `visual_capture` for diagnostics; the
  declaration alone no longer invalidates the pair.

The same precision applies inside the capture check. `ui.live-app` now records
console errors, page errors, navigation errors and failed responses separately.
The browser's automatic `/favicon.ico` 404 is classified as benign noise; every
other resource 404 and every JavaScript page error remains blocking.
Runtime-lock verification is reported in the observations but no longer gates
`ui.live-app`: it is already the `visual_capture` guardrail's job, and folding
it into the solution check made the check unable to pass for reasons unrelated
to the application.

## Alternatives considered

- **Always required (previous behavior):** rejected. It invalidates complete
  non-UI pairs, as the MDF-1 pilot showed.
- **Always optional:** rejected. Visual-scored benchmarks could become eligible
  with a zero visual dimension and a missing capture.
- **Trust the per-suite declaration alone:** rejected as the sole rule. The
  declaration is still necessary, but it is not evidence that a score depends
  on the capture.
- **Add a new `visual.required` spec field:** deferred. It would require a
  schema change in every suite before the policy could take effect, while the
  scoring contract already carries the needed information.

## Open questions

- Other non-favicon resource 404s currently remain blocking. Whether a 404 for
  a non-critical image or optional asset should also be benign is not decided;
  a missing script, stylesheet, or data file is a real defect, so the default
  stays conservative.
- The automated pipeline still starts live review and runs the visual stage for
  every benchmark, and the spec schema still requires a `visual` section. This
  change only makes the eligibility gate precise; skipping the visual stage for
  benchmarks with no visual deliverable would need a separate spec/schema
  decision.
