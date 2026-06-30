"""Resilience tests — the twin survives a node dying mid-run (Phase 7, spec 02/06).

Spec 02 requires the edge to **never block on central** (escalation is fire-and-forget) and
to keep triaging if central is offline. This drives the in-process twin on a virtual clock
and 'kills' nodes by unsubscribing them from the bus, asserting:

  A. Baseline — inject a fault → edge escalates AND central diagnoses.
  B. Central down — edges keep escalating, central goes silent, nothing crashes.
  C. Central restored — diagnoses resume on the next escalation.
  D. One edge down — the system survives and the other edge keeps triaging.

  python -m experiments.resilience --use-case factory
"""
from __future__ import annotations

import argparse

from common import topics
from edge.selftest import SCENARIO
from twin.engine import TwinEngine

DT = 1.0


def _step(eng, clk, n):
    for _ in range(n):
        clk["t"] += DT
        eng.step_once()


def _escs(eng):
    return eng.state._escalation_count


def _diags(eng):
    return sum(1 for e in eng.state.events if e["type"] == "diagnosis")


def _anomaly_cycle(eng, clk, machine, fault, sev=0.9):
    """Return the machine to NORMAL then drive a fresh ANOMALY so the edge re-enters
    ANOMALY and escalates again (edges escalate on *entering* ANOMALY)."""
    eng.clear(machine)
    _step(eng, clk, 3)
    eng.inject(machine, fault, severity=sev, onset="immediate")
    _step(eng, clk, 3)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--use-case", default="factory", choices=["factory", "home"])
    args = ap.parse_args()

    clk = {"t": 0.0}
    eng = TwinEngine(args.use_case, clock=lambda: clk["t"])
    root = eng.root
    machine = eng.edges[0].machine
    fault = SCENARIO[machine][0]
    results = {}

    try:
        _step(eng, clk, 2)
        # A — baseline healthy chain
        _anomaly_cycle(eng, clk, machine, fault)
        results["A baseline (edge escalates + central diagnoses)"] = _escs(eng) > 0 and _diags(eng) > 0

        # B — kill central
        n = eng.bus.unsubscribe(eng.central.on_escalation)
        eng.bus.unsubscribe(eng.central.on_telemetry)
        esc_before, diag_before = _escs(eng), _diags(eng)
        _anomaly_cycle(eng, clk, machine, fault)
        results["B central down (edges keep escalating)"] = _escs(eng) > esc_before
        results["B central down (central goes silent)"] = _diags(eng) == diag_before
        print(f"  [killed central — removed {n} subscription(s)]")

        # C — restore central
        eng.bus.subscribe(f"{root}/escalation", eng.central.on_escalation)
        eng.bus.subscribe(topics.telemetry_wildcard(root), eng.central.on_telemetry)
        diag_before = _diags(eng)
        _anomaly_cycle(eng, clk, machine, fault)
        results["C central restored (diagnoses resume)"] = _diags(eng) > diag_before
        print("  [restored central]")

        # D — kill one edge; the other must keep working
        if len(eng.edges) > 1:
            victim = eng.edges[1]
            eng.bus.unsubscribe(victim.on_telemetry)
            print(f"  [killed edge {victim.device_id} ({victim.machine})]")
            esc_before = _escs(eng)
            _anomaly_cycle(eng, clk, machine, fault)        # fault on the *surviving* edge
            results["D one edge down (other edge still triages)"] = _escs(eng) > esc_before
    except Exception as exc:  # any crash in the chain is a resilience failure
        print(f"  !! exception during run: {type(exc).__name__}: {exc}")
        results["no crash under node failure"] = False
    else:
        results["no crash under node failure"] = True

    print("\n========== RESILIENCE ==========")
    ok = True
    for label, passed in results.items():
        ok = ok and passed
        print(f"  [{'PASS' if passed else 'FAIL'}] {label}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
