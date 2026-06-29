"""Broker-free self-test of the digital twin (Phase 5 checkpoint, spec 05).

Runs the whole twin in-process (sim → edge → central → state mirror) for one use case,
injects a fault, and verifies the mirror reflects it: the machine reaches WATCH/ANOMALY,
the timeline shows the full chain, and the scorecard reports a sensible time-to-detect.
Writes the resulting twin/state.json for inspection.

  python -m twin.selftest --use-case factory
"""
from __future__ import annotations

import argparse
import time

from edge.selftest import SCENARIO
from twin.engine import TwinEngine


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--use-case", default="factory", choices=["factory", "home"])
    ap.add_argument("--tick-hz", type=float, default=4.0)
    ap.add_argument("--timeout-s", type=float, default=12.0)
    ap.add_argument("--out", default="twin/state.json")
    args = ap.parse_args()

    eng = TwinEngine(args.use_case, tick_hz=args.tick_hz)
    machine = next(iter(eng.sims))
    fault = SCENARIO[machine][0]

    eng.start()
    print(f"twin running ({args.use_case}, root={eng.root}); machines={list(eng.sims)}")
    time.sleep(1.5)                                    # a little NORMAL baseline first
    print(f"injecting {fault} on {machine} (sev 0.85)…")
    eng.inject(machine, fault, severity=0.85)

    detected = False
    deadline = time.time() + args.timeout_s
    while time.time() < deadline:
        sc = eng.get_state()["machines"][machine]["scorecard"]
        if sc["detected"]:
            detected = True
            # give the chain another moment to escalate + diagnose
            time.sleep(2.0)
            break
        time.sleep(0.25)

    state = eng.get_state()
    eng.state.write(args.out)
    eng.stop()

    mv = state["machines"][machine]
    sc = mv["scorecard"]
    print(f"\n--- {machine} ---")
    print(f"  edge_state={mv['edge_state']} conf={mv['edge_confidence']} "
          f"ground_truth={mv['ground_truth_fault']}")
    print(f"  scorecard: {sc}")
    print(f"  active_faults: {state['active_faults']}")
    print(f"  central diagnosis: {(state['central']['last_diagnosis'] or {}).get('root_cause')}")
    print(f"  metrics: {state['metrics']}")
    print("\n  timeline (newest first):")
    for ev in state["recent_events"][:8]:
        print(f"    {ev['type']:<12} {ev.get('summary','')}")

    types = {ev["type"] for ev in state["recent_events"]}
    chain_ok = {"fault_onset", "escalation", "diagnosis"} <= types
    ttd_ok = sc["time_to_detect_s"] is not None and sc["time_to_detect_s"] <= 6.0
    print(f"\nCHECKPOINT fault detected:            {'PASS' if detected else 'FAIL'}")
    print(f"CHECKPOINT full chain in timeline:    {'PASS' if chain_ok else 'FAIL'}")
    print(f"CHECKPOINT sensible time-to-detect:   {'PASS' if ttd_ok else 'FAIL'} "
          f"({sc['time_to_detect_s']}s)")
    print(f"state written to {args.out}")
    return 0 if (detected and chain_ok and ttd_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
