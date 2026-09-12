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
from statistics import mean, pstdev

from common import config_check, prompts, verdict
from edge import rules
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
        return verdict.normal()
    cause = FAULT_CAUSE.get(fault, fault.replace("_", " "))
    if severity < anomaly:
        return {"state": "WATCH", "confidence": round(0.45 + 0.2 * severity, 2),
                "summary": f"early signs of {cause}", "suspected_cause": cause,
                "recommend_escalate": False}
    return {"state": "ANOMALY", "confidence": round(min(0.95, 0.6 + 0.35 * severity), 2),
            "summary": f"{cause} — intervention recommended", "suspected_cause": cause,
            "recommend_escalate": True}


def _scenarios(machine: str, severities: list[float], seed: int,
               holdout: set[float] = frozenset(), is_train: bool = False,
               n_normal: int = 1):
    """(fault, severity, sim_seed) triples for one base seed. Held-out severities are
    excluded from *train* seeds (spec 16 R7: the test split must contain conditions never
    trained on). NORMAL is repeated ``n_normal`` times with derived sim seeds so the class
    balance doesn't skew fault-heavy (--balance-normal)."""
    for j in range(n_normal):
        yield (None, 0.0, seed if j == 0 else seed + 100003 * j)
    for f in sorted(FAULTS):
        if applies_to(f, machine):
            for s in severities:
                if is_train and s in holdout:
                    continue
                yield (f, s, seed)


def _separable(window: deque, shadow: deque, sensor_names, min_sep: float) -> bool:
    """Is this (fault) window statistically distinguishable from its paired no-fault run?
    True when ANY rule sensor's mean shifts by ≥ min_sep × the no-fault std — otherwise the
    label would teach the model to 'detect' something inside the noise floor (spec 16 R7)."""
    for s in sensor_names:
        a = [w[s] for w in window if s in w]
        b = [w[s] for w in shadow if s in w]
        if not a or not b:
            continue
        denom = pstdev(b) if len(b) > 1 else 0.0
        if abs(mean(a) - mean(b)) >= min_sep * (denom or 1e-9):
            return True
    return False


def _example(edge_cfg: dict, window: deque, fault: str | None, severity: float,
             watch: float, anomaly: float) -> dict:
    rules_eff = {s: dict(r) for s, r in edge_cfg["rules"].items()}
    latest = window[-1]
    trends = rules.compute_trends(list(window), rules_eff.keys())
    user = prompts.render_window(latest, trends, rules_eff, edge_cfg.get("cause_map", {}))
    system = prompts.edge_system_prompt(edge_cfg)
    label = derive_label(fault, severity, watch, anomaly)
    return {"messages": [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
        {"role": "assistant", "content": json.dumps(label)},
    ]}


def generate(edge_cfg: dict, sim_cfg: dict, seeds: range, severities: list[float],
             per_scenario: int, watch: float, anomaly: float,
             holdout_severities: set[float] = frozenset(), balance_normal: bool = False,
             min_separation: float = 0.0, stats: dict | None = None):
    """Yield (seed, example) so the caller can split by seed with no scenario leakage.

    Spec 16 R7 knobs: ``holdout_severities`` never appear in train-seed examples;
    ``balance_normal`` emits as many NORMAL scenarios as one fault's severity sweep;
    ``min_separation`` > 0 drops fault-labeled windows indistinguishable from a paired
    no-fault run (counted in ``stats['dropped_inseparable']``)."""
    machine = sim_cfg["machine"]
    win = edge_cfg.get("window_size", 30)
    n_normal = len(severities) if balance_normal else 1
    for seed in seeds:
        is_train = _split(seed, seeds) == "train"
        for fault, sev, sim_seed in _scenarios(machine, severities, seed,
                                               holdout_severities, is_train, n_normal):
            sim = MachineSimulator({**sim_cfg, "seed": sim_seed})
            # Paired no-fault run (same seed → same noise) for the separability check.
            check_sep = min_separation > 0 and fault is not None
            shadow_sim = MachineSimulator({**sim_cfg, "seed": sim_seed}) if check_sep else None
            if fault:
                sim.inject(fault, severity=sev, onset="immediate")
            label_state = derive_label(fault, sev, watch, anomaly)["state"]
            window: deque = deque(maxlen=win)
            shadow: deque = deque(maxlen=win)
            # Fill the window (first `win` steps), then sample `per_scenario` consecutive
            # full windows so trends are populated exactly as at inference time.
            for _ in range(win + per_scenario - 1):
                window.append(sim.step()["sensors"])
                if shadow_sim is not None:
                    shadow.append(shadow_sim.step()["sensors"])
                if len(window) == win:
                    if (check_sep and label_state != "NORMAL"
                            and not _separable(window, shadow, edge_cfg["rules"].keys(),
                                               min_separation)):
                        if stats is not None:
                            stats["dropped_inseparable"] = stats.get("dropped_inseparable", 0) + 1
                        continue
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
    ap.add_argument("--holdout-severities", default="",
                    help="severities excluded from TRAIN seeds (spec 16 R7), e.g. 0.35,0.9")
    ap.add_argument("--balance-normal", action=argparse.BooleanOptionalAction, default=True,
                    help="emit as many NORMAL scenarios as one fault's severity sweep")
    ap.add_argument("--min-separation", type=float, default=0.0,
                    help="drop fault windows whose mean shift is < this many no-fault stds")
    args = ap.parse_args()

    edge_cfg = load_config(args.edge_config)
    sim_cfg = load_config(args.sim_config)
    config_check.check_pair(edge_cfg, sim_cfg)                 # fail fast (spec 16 R5)
    machine = sim_cfg["machine"]
    seeds = range(args.seeds)
    sevs = [float(x) for x in args.severities.split(",")]
    holdout = {float(x) for x in args.holdout_severities.split(",") if x}
    os.makedirs(args.out_dir, exist_ok=True)

    stats: dict = {}
    buckets: dict[str, list] = {"train": [], "val": [], "test": []}
    for seed, ex in generate(edge_cfg, sim_cfg, seeds, sevs, args.per_scenario,
                             args.watch, args.anomaly, holdout_severities=holdout,
                             balance_normal=args.balance_normal,
                             min_separation=args.min_separation, stats=stats):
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
    if holdout:
        print(f"  held out of train (val/test only): severities {sorted(holdout)}")
    if stats.get("dropped_inseparable"):
        print(f"  dropped {stats['dropped_inseparable']} fault windows indistinguishable "
              f"from no-fault (< {args.min_separation}σ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
