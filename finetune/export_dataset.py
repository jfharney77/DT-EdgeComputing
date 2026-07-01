"""Training-data export from the twin (spec 07, R1/R2).

Replays simulated scenarios and emits a supervised, instruction-tuning dataset per asset.
Each example pairs **the exact input the edge agent would see** (the same system prompt +
rendered window that edge/slm.py sends the model) with a **target verdict** derived from
the simulator's `_ground_truth` (active fault + severity). Because train and inference use
the identical prompt, a model fine-tuned on this data drops straight into the edge agent by
pointing `model:` at it (spec 02).

  # per-asset JSONL (train/val/test) into finetune/data/
  python -m finetune.export_dataset --edge-config config/edge-01.yaml --sim-config config/mill.yaml

Label source A (ground truth) is implemented here. Label source B (distilling the central
LLM) is the same pipeline with the teacher's verdict as the target — see finetune/README.md.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import deque

from edge import rules, slm
from edge.run_edge import load_config
from sim.machine_simulator import MachineSimulator
from sim.faults import FAULTS, applies_to

# Human-readable cause per fault, for the label's suspected_cause (train == the phrasing we
# want the edge model to emit). Keeps NORMAL causes null.
FAULT_CAUSE = {
    "bearing_wear": "bearing wear or spindle imbalance",
    "tool_breakage": "tool breakage or overload",
    "seal_leak": "seal leak",
    "intake_blockage": "intake blockage",
    "refrigerant_leak": "refrigerant leak",
    "short_cycling": "compressor short-cycling",
    "fan_motor_wear": "fan or compressor wear",
    "connector_overheat": "connector overheat",
    "grid_brownout": "grid brownout / undervoltage",
    "charge_fault": "charge fault",
}


def derive_label(fault: str | None, severity: float, watch: float, anomaly: float) -> dict:
    """Ground-truth verdict from the injected fault + severity (spec 07 R1 source A).

    Severity bands map to NORMAL/WATCH/ANOMALY; recommend_escalate follows spec-02 logic
    (escalate on ANOMALY). Teaching the *severity → state* mapping is what lets a tuned
    model detect earlier/steadier than the threshold rules."""
    if not fault or severity < watch:
        return {"state": "NORMAL", "confidence": 0.9, "summary": "all sensors within normal range",
                "suspected_cause": None, "recommend_escalate": False}
    cause = FAULT_CAUSE.get(fault, fault.replace("_", " "))
    if severity < anomaly:
        return {"state": "WATCH", "confidence": round(0.45 + 0.2 * severity, 2),
                "summary": f"early signs of {cause}", "suspected_cause": cause,
                "recommend_escalate": False}
    return {"state": "ANOMALY", "confidence": round(min(0.95, 0.6 + 0.35 * severity), 2),
            "summary": f"{cause} — intervention recommended", "suspected_cause": cause,
            "recommend_escalate": True}


def _scenarios(machine: str, severities: list[float]):
    """(fault, severity) pairs for this asset: a no-fault NORMAL case + each applicable
    fault across the severity range (WATCH/ANOMALY spread)."""
    yield (None, 0.0)
    for f in sorted(FAULTS):
        if applies_to(f, machine):
            for s in severities:
                yield (f, s)


def _example(edge_cfg: dict, window: deque, fault: str | None, severity: float,
             watch: float, anomaly: float) -> dict:
    rules_eff = {s: dict(r) for s, r in edge_cfg["rules"].items()}
    latest = window[-1]
    trends = rules.compute_trends(list(window), rules_eff.keys())
    user = slm._render_window(latest, trends, rules_eff, edge_cfg.get("cause_map", {}))
    system = slm._system_prompt(edge_cfg)
    verdict = derive_label(fault, severity, watch, anomaly)
    return {"messages": [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
        {"role": "assistant", "content": json.dumps(verdict)},
    ]}


def generate(edge_cfg: dict, sim_cfg: dict, seeds: range, severities: list[float],
             per_scenario: int, watch: float, anomaly: float):
    """Yield (seed, example) so the caller can split by seed with no scenario leakage."""
    machine = sim_cfg["machine"]
    win = edge_cfg.get("window_size", 30)
    for seed in seeds:
        for fault, sev in _scenarios(machine, severities):
            sim = MachineSimulator({**sim_cfg, "seed": seed})
            if fault:
                sim.inject(fault, severity=sev, onset="immediate")
            window: deque = deque(maxlen=win)
            # Fill the window (first `win` steps), then sample `per_scenario` consecutive
            # full windows so trends are populated exactly as at inference time.
            for _ in range(win + per_scenario - 1):
                window.append(sim.step()["sensors"])
                if len(window) == win:
                    yield seed, _example(edge_cfg, window, fault, sev, watch, anomaly)


def _split(seed: int, seeds: range) -> str:
    """Deterministic split by seed (never leak a scenario across splits, spec 07 R2)."""
    n = len(seeds)
    idx = list(seeds).index(seed)
    if idx < int(0.7 * n):
        return "train"
    return "val" if idx < int(0.85 * n) else "test"


def main() -> int:
    ap = argparse.ArgumentParser(description="Export per-asset fine-tuning JSONL (spec 07)")
    ap.add_argument("--edge-config", required=True)
    ap.add_argument("--sim-config", required=True)
    ap.add_argument("--out-dir", default="finetune/data")
    ap.add_argument("--seeds", type=int, default=20, help="number of scenario seeds")
    ap.add_argument("--severities", default="0.2,0.35,0.5,0.7,0.9")
    ap.add_argument("--per-scenario", type=int, default=3, help="windows sampled per scenario")
    ap.add_argument("--watch", type=float, default=0.25, help="severity ≥ this ⇒ at least WATCH")
    ap.add_argument("--anomaly", type=float, default=0.55, help="severity ≥ this ⇒ ANOMALY")
    args = ap.parse_args()

    edge_cfg = load_config(args.edge_config)
    sim_cfg = load_config(args.sim_config)
    machine = sim_cfg["machine"]
    seeds = range(args.seeds)
    sevs = [float(x) for x in args.severities.split(",")]
    os.makedirs(args.out_dir, exist_ok=True)

    buckets: dict[str, list] = {"train": [], "val": [], "test": []}
    for seed, ex in generate(edge_cfg, sim_cfg, seeds, sevs, args.per_scenario,
                             args.watch, args.anomaly):
        buckets[_split(seed, seeds)].append(ex)

    counts = {}
    for split, rows in buckets.items():
        path = os.path.join(args.out_dir, f"{machine}.{split}.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
        # class balance report (spec 07 R2)
        states = {}
        for r in rows:
            st = json.loads(r["messages"][-1]["content"])["state"]
            states[st] = states.get(st, 0) + 1
        counts[split] = (len(rows), states)
        print(f"  {path}: {len(rows)} examples  {states}")

    total = sum(c[0] for c in counts.values())
    print(f"asset={machine}  total={total}  "
          f"(train/val/test = {counts['train'][0]}/{counts['val'][0]}/{counts['test'][0]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
