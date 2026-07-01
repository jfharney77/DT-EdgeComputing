# Spec 11 — Testing & CI Hardening

> **Improvement spec** (from [`../CRITICISMS.md`](../CRITICISMS.md) §1.1 / group A). Makes
> correctness enforceable rather than eyeballed, and covers the currently-untested live path.

## Purpose
Today "verification" is a set of `*/selftest.py` scripts that `print("PASS/FAIL")`; nothing
is asserted by a test runner, there is no CI, and the **MQTT/broker path and `docker compose
up` have never actually been exercised** (all checkpoints use the broker-free in-process
path). Regressions are caught only if a human re-runs the right script. This spec makes the
suite executable, asserted, and continuous — and closes the demo-vs-real gap.

## Requirements

### R1 — pytest suite (broker-free, deterministic)
Convert the existing self-tests into `pytest` cases with real `assert`s, one module per area,
seeded and offline (no network, no Ollama) by default:
- `sim` — determinism given a seed; fault deltas move the right sensors in the right direction.
- `edge` — rule classifier NORMAL→WATCH→ANOMALY; SLM **fallback to rules** when the model is
  unreachable / emits invalid JSON (inject a fake HTTP failure).
- `central` — `rule_diagnose` single-machine vs. `line_wide` correlation; control/ack/diagnosis
  published; de-dupe by `msg_id`.
- `twin` — `TwinState` aggregation, scorecard time-to-detect, event timeline chain.
- `experiments` — resilience invariants (edges keep escalating with central detached).
- `finetune` — label derivation from `_ground_truth`; **no scenario-seed leakage** across
  train/val/test.

### R2 — broker-backed integration test (opt-in)
One test that starts a real Mosquitto (testcontainers, or a CI service container) and runs a
full chain over MQTT: `run_simulator` + `run_edge` + `run_central` + `run_twin`, injects a
fault, and asserts an escalation → diagnosis → control message the edge applies. Marked
`@pytest.mark.integration` and skipped when no broker is available.

### R3 — CI workflow
A GitHub Actions workflow that on every push/PR: lints, runs the R1 suite (stdlib-only job,
no Ollama), and runs the harnesses (`experiments.run_scenarios`, `experiments.resilience`) as
smoke tests. A separate opt-in job runs R2 with a Mosquitto service. Model/GPU tests
(`finetune.evaluate`, `bench_models`) are **not** in CI (need Ollama) but are marked so they
can be run on demand.

### R4 — determinism & isolation gates
Tests must be deterministic (seeded) and hermetic: no real network, no wall-clock dependence
(depends on spec 13 R2 injected clock). Any test needing Ollama/GPU/broker is marked and
excluded from the default run.

### R5 — keep the demo UX
The friendly `python -m X.selftest` entry points stay (thin wrappers over, or generators of,
the pytest assertions) so the beginner-facing "run this and watch it pass" story survives.

## Acceptance criteria
- `pytest` passes locally with **no broker and no Ollama**.
- CI runs the suite + harness smoke tests on every push; a deliberately broken verdict schema
  (or a regressed threshold) fails a test.
- The integration test passes against a real broker and proves the full escalation→control chain.
- Every model/GPU/broker test is marked and skipped by default.
