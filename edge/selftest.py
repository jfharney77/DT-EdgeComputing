"""Broker-free self-test of an edge agent (Phase 2 checkpoint).

Wires a MachineSimulator straight into an EdgeAgent in-process, captures everything
the agent would publish, drives the fault from NORMAL -> WATCH -> ANOMALY, and prints
the resulting timeline + escalations + peer activity. No MQTT, no installs.

  python -m edge.selftest --edge-config config/edge-01.yaml --sim-config config/mill.yaml
"""
from __future__ import annotations

import argparse
import itertools

from common import config_check, ollama
from edge import slm
from edge.edge_agent import EdgeAgent
from edge.run_edge import load_config
from sim.machine_simulator import MachineSimulator

# machine -> (fault, watch_severity, anomaly_severity)
SCENARIO = {
    "cnc_mill": ("bearing_wear", 0.3, 0.7),
    "hydraulic_pump": ("seal_leak", 0.6, 1.0),
    "hvac": ("refrigerant_leak", 0.5, 0.9),
    "ev_charger": ("connector_overheat", 0.5, 1.0),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--edge-config", required=True)
    ap.add_argument("--sim-config", required=True)
    ap.add_argument("--ticks-per-phase", type=int, default=6)
    ap.add_argument("--backend", choices=["rules", "slm"], default="rules",
                    help="triage backend (slm needs Ollama reachable; falls back to rules)")
    ap.add_argument("--cv-export", action="store_true",
                    help="with --backend slm, write twin/cv_states/{device}.json (spec 10)")
    args = ap.parse_args()

    edge_cfg = load_config(args.edge_config)
    sim_cfg = load_config(args.sim_config)
    config_check.check_pair(edge_cfg, sim_cfg)  # fail fast on config typos (spec 16 R5)
    edge_cfg["triage_interval_s"] = 0  # triage every tick for a tight demo

    classify = slm.build_classifier(edge_cfg, backend=args.backend, cv_export=args.cv_export)
    if args.backend == "slm":
        print(f"[selftest] SLM backend: model={edge_cfg.get('model')} "
              f"host={edge_cfg.get('ollama_host') or ollama.default_host()} "
              f"(falls back to rules on failure)")

    captured = {"status": [], "escalation": [], "peer": []}
    tick = itertools.count()
    cur = {"t": 0}

    def publish(topic, payload, qos=0, retain=False):
        if topic.endswith("/status"):
            captured["status"].append((cur["t"], payload))
        elif topic.endswith("/escalation"):
            captured["escalation"].append((cur["t"], payload))
        elif topic.endswith("/peer/alert"):
            captured["peer"].append((cur["t"], payload))

    agent = EdgeAgent(edge_cfg, publish, classify=classify)
    sim = MachineSimulator(sim_cfg)
    machine = sim_cfg["machine"]
    fault, watch_sev, anom_sev = SCENARIO[machine]

    def run_phase(label, n):
        print(f"\n--- {label} ---")
        for _ in range(n):
            cur["t"] = next(tick)
            sample = sim.step()
            agent.on_telemetry("t", sample)
            st = captured["status"][-1][1] if captured["status"] else {}
            gt = sample["_ground_truth"]
            print(f"  tick {cur['t']:>2}  state={st.get('state','?'):<8} "
                  f"conf={st.get('confidence','-')!s:<5} "
                  f"truth={gt['active_fault'] or 'none'}@{gt['severity']}  "
                  f"| {st.get('summary','')[:60]}")

    run_phase("PHASE 1: normal operation", args.ticks_per_phase)
    sim.inject(fault, severity=watch_sev, onset="immediate")
    run_phase(f"PHASE 2: inject {fault} (sev {watch_sev})", args.ticks_per_phase)
    sim.inject(fault, severity=anom_sev, onset="immediate")
    run_phase(f"PHASE 3: worsen {fault} (sev {anom_sev})", args.ticks_per_phase)

    # Demonstrate peer reaction (deliver a synthetic neighbour alert).
    print("\n--- PHASE 4: receive a peer alert ---")
    cur["t"] = next(tick)
    agent.on_peer("peer", {"from": edge_cfg.get("peer_device", "other"),
                           "machine": "neighbour", "state": "ANOMALY",
                           "note": "high-draw cycle / anomaly next door"})

    print("\n========== SUMMARY ==========")
    states = [s.get("state") for _, s in captured["status"]]
    print(f"states seen (in order): {' -> '.join(_dedupe(states))}")
    print(f"escalations: {len(captured['escalation'])}")
    for t, e in captured["escalation"]:
        print(f"  @tick {t}: {e['triage']['suspected_cause']} "
              f"(conf {e['triage']['confidence']}, msg_id {e['msg_id'][:8]})")
    print(f"peer messages: {len(captured['peer'])}")
    for t, p in captured["peer"]:
        print(f"  @tick {t}: {p['from']} [{p['state']}] {p['note']}")

    transitioned = "NORMAL" in states and "WATCH" in states and "ANOMALY" in states
    print(f"\nCHECKPOINT NORMAL->WATCH->ANOMALY: {'PASS' if transitioned else 'FAIL'}")
    print(f"CHECKPOINT escalation emitted:    "
          f"{'PASS' if captured['escalation'] else 'FAIL'}")
    return 0


def _dedupe(seq):
    out = []
    for x in seq:
        if not out or out[-1] != x:
            out.append(x)
    return out


if __name__ == "__main__":
    raise SystemExit(main())
