"""Broker-free self-test of the central node (Phase 4 checkpoint, spec 03).

Drives real edge agents off the simulator to produce genuine escalations, feeds them to a
CentralAgent, and proves the full loop with no MQTT and no model:

  1. SINGLE  — one escalation yields a coherent diagnosis + acknowledgement, and the
     control message it pushes is applied by the edge device (edge.pushed updates).
  2. CORRELATED — two escalations from two machines within the correlation window yield a
     single line_wide diagnosis naming both, whose explanation references the timing.

  python -m central.selftest --central-config config/central-01.yaml
"""
from __future__ import annotations

import argparse

import yaml

from common import scenarios
from central import llm
from central.central_agent import CentralAgent
from edge.edge_agent import EdgeAgent
from edge.run_edge import load_config
from edge.selftest import SCENARIO
from sim.machine_simulator import MachineSimulator


def device_pairs_for_root(root: str) -> list[dict]:
    """The edge/sim config pairs of the scenario with this topic root (config/scenarios/),
    so the self-test's edges match the central it is testing."""
    try:
        return scenarios.by_root(root)["devices"]
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def drive_to_escalation(edge_path: str, sim_path: str, fault: str, severity: float,
                        max_ticks: int = 40):
    """Run an EdgeAgent on its simulator with a fault injected until it escalates.
    Returns (agent, escalation_payload, control_topic)."""
    edge_cfg = load_config(edge_path)
    edge_cfg["triage_interval_s"] = 0  # triage every tick
    sim_cfg = load_config(sim_path)
    captured = {}

    def publish(topic, payload, qos=0, retain=False):
        if topic.endswith("/escalation"):
            captured["esc"] = payload

    agent = EdgeAgent(edge_cfg, publish)
    sim = MachineSimulator(sim_cfg)
    sim.inject(fault, severity=severity, onset="immediate")
    for _ in range(max_ticks):
        agent.on_telemetry("t", sim.step())
        if "esc" in captured:
            break
    control_topic = agent.topics["control"]
    return agent, captured.get("esc"), control_topic


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--central-config", default=None,
                    help="path to a central yaml (default: the factory scenario's)")
    ap.add_argument("--scenario", help="scenario name from config/scenarios/ — resolves "
                                       "--central-config from its `central:` key")
    ap.add_argument("--backend", choices=["rules", "llm"], default="rules")
    args = ap.parse_args()
    if not args.central_config:
        try:
            args.central_config = scenarios.load(args.scenario or "factory")["central"]
        except ValueError as exc:
            ap.error(str(exc))

    cfg = load_config(args.central_config)
    diagnose = llm.make_llm_diagnoser(cfg) if args.backend == "llm" else None
    if args.backend == "llm":
        print(f"[selftest] LLM backend: model={cfg.get('model')} (falls back to rules)")

    clk = {"t": 1000.0}
    sent = []  # (topic, payload)

    def central_publish(topic, payload, qos=0, retain=False):
        sent.append((topic, payload))

    central = CentralAgent(cfg, central_publish, clock=lambda: clk["t"], diagnose=diagnose)

    # Pick two devices of the central's own use case, with an anomaly-grade fault each.
    pairs = device_pairs_for_root(cfg["root"])[:2]
    machines = [load_config(p["edge"])["machine"] for p in pairs]
    faults = [(SCENARIO[m][0], SCENARIO[m][2]) for m in machines]  # (fault, anomaly severity)

    # ---- PHASE 1: single escalation + control applied by the edge -------------------
    print("\n=== PHASE 1: single escalation → diagnosis → control applied by edge ===")
    edge1, esc1, ctrl1_topic = drive_to_escalation(
        pairs[0]["edge"], pairs[0]["sim"], faults[0][0], faults[0][1])
    assert esc1, f"{pairs[0]['edge']} did not escalate"
    print(f"  edge {esc1['device_id']} escalated: {esc1['triage']['suspected_cause']} "
          f"(implicated={esc1.get('implicated', {}).get('sensor')})")

    sent.clear()
    central.on_escalation("escalation", esc1)
    diag = central.last_diagnosis
    print(f"  diagnosis: scope={diag['scope']} severity={diag['severity']}")
    print(f"             root_cause={diag['root_cause']}")
    print(f"             action={diag['recommended_action']}")

    # Find + apply the control message that came back to edge-01.
    control_msgs = [p for t, p in sent if t == ctrl1_topic]
    assert control_msgs, "central sent no control/ack to the escalating device"
    before = dict(edge1.pushed)
    for p in control_msgs:
        edge1.on_control(ctrl1_topic, p)
    applied = {k: v for k, v in edge1.pushed.items() if before.get(k) != v}
    print(f"  control pushed to {esc1['device_id']}: "
          f"{control_msgs[0].get('threshold_updates') or '(ack only)'}")
    print(f"  edge applied thresholds: {applied or '(none)'}")

    diag_records = [p for t, p in sent if t.endswith("/central/diagnosis")]
    p1_ok = (diag is not None and diag["scope"] == "single_machine"
             and len(control_msgs) >= 1 and len(diag_records) == 1
             and (not diag["threshold_updates"] or applied))

    # ---- PHASE 2: two correlated escalations → one line-wide diagnosis --------------
    print("\n=== PHASE 2: correlated escalations (both machines within window) → line_wide ===")
    _edge2, esc2, _ = drive_to_escalation(
        pairs[1]["edge"], pairs[1]["sim"], faults[1][0], faults[1][1])
    assert esc2, f"{pairs[1]['edge']} did not escalate"

    clk["t"] = 2000.0
    central2 = CentralAgent(cfg, central_publish, clock=lambda: clk["t"], diagnose=diagnose)
    central2.on_escalation("escalation", esc1)   # mill first
    clk["t"] += 10.0                              # 10s later, within correlation_window_s
    central2.on_escalation("escalation", esc2)    # pump
    diag2 = central2.last_diagnosis
    print(f"  diagnosis: scope={diag2['scope']} severity={diag2['severity']}")
    print(f"             correlated_devices={diag2['correlated_devices']}")
    print(f"             explanation={diag2['explanation']}")

    p2_ok = (diag2["scope"] == "line_wide"
             and set(diag2["correlated_devices"]) >= {esc1["device_id"], esc2["device_id"]})

    print("\n========== SUMMARY ==========")
    print(f"CHECKPOINT single diagnosis + control applied: {'PASS' if p1_ok else 'FAIL'}")
    print(f"CHECKPOINT correlated → line_wide naming both:  {'PASS' if p2_ok else 'FAIL'}")
    return 0 if (p1_ok and p2_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
