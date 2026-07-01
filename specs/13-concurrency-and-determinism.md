# Spec 13 — Concurrency & Determinism

> **Improvement spec** (from [`../CRITICISMS.md`](../CRITICISMS.md) §1.3 / group C). Make the
> twin state safe under concurrent access and the simulator fully reproducible.

## Purpose
Two latent defects: (1) the dashboard's `TwinEngine` mutates `TwinState` on its background
thread while the HTTP handler calls `state.snapshot()` on another thread **with no lock** —
`snapshot()` iterates dicts/deques the engine is writing, risking torn reads or "dict changed
size during iteration"; (2) `MachineSimulator` reads `time.monotonic()` internally for the
workload cycle and fault ramp, so spec-01's "deterministic given a seed" is only partly true
and **ramp-onset faults don't work under the virtual clock** the harnesses use (they had to
fall back to `immediate`). This spec fixes both.

## Requirements

### R1 — thread-safe twin state
`TwinState` guards its mutable state with a lock: `apply()` writes under the lock, and
`snapshot()` returns a **consistent deep copy** taken under the same lock. The dashboard's
`/api/state` and the engine thread can no longer interleave a read with a partial write.

### R2 — injected clock in the simulator
`MachineSimulator` takes an injected clock/tick source instead of calling `time.monotonic()`
directly. `TwinEngine` passes its shared clock (already injected into state/edges/central) to
the sims, so a caller driving virtual time via `step_once()` gets deterministic telemetry
**and working ramp-onset faults**. Real-time runs pass a wall-clock source (unchanged
behaviour).

### R3 — robust in-process bus
`InProcBus.publish` isolates each subscriber in its own `try/except` so one failing subscriber
no longer aborts delivery to the others; delivery-order assumptions are documented; the
`retained` map is bounded (or documented as intentionally unbounded with a cap).

### R4 — reproducibility
Given the same seed + tick sequence, a twin run produces **byte-identical** telemetry and an
identical scorecard across repeats (no wall-clock leakage). Add a determinism test asserting
this, plus a ramp-onset detection test that only passes once R2 lands.

## Acceptance criteria
- A stress test running the engine thread while hammering `snapshot()` concurrently completes
  with no exceptions and no inconsistent snapshots.
- With the injected clock, a **ramp-onset** fault detected under virtual time yields a sensible
  time-to-detect (today only `immediate` works in the harnesses).
- Two identical seeded runs produce identical output.
- A subscriber that raises does not stop the other subscribers from receiving a message.
