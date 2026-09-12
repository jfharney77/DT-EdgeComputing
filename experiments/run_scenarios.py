"""Experiment harness — detection-sensitivity sweep + correlation (Phase 7, spec 06).

Runs the whole twin in-process on a **virtual clock** (fast + deterministic, no broker, no
sleeping) over a battery of scenarios and prints a scorecard report you can use to tune
thresholds/prompts and to compare backends (rules vs. an Ollama SLM):

  * Sensitivity sweep — for each machine, inject its fault at a range of severities and
    report the resulting edge state, whether it escalated, and whether the central's
    root-cause matched ground truth. The lowest severity that reaches ANOMALY is the
    detection threshold (lower = more sensitive).
  * Control cells — the same machine with **no** fault, so false escalations are visible
    and escalation precision is a real number rather than an assumption.
  * Correlation — inject both machines together and confirm the central produces one
    line-wide diagnosis naming both.

Every run is recorded to ``experiments/results/<UTC-timestamp>/`` (``manifest.json`` +
``raw.jsonl``) so it can be re-derived later; render it with ``experiments.report``.

  python -m experiments.run_scenarios --use-case factory
  python -m experiments.run_scenarios --use-case factory --backends rules,slm --severities 0.2,0.5,1.0
  python -m experiments.run_scenarios --use-case factory --seed 1234 --results-name baseline
"""
from __future__ import annotations

import argparse
import time

from common import prompts
from edge.selftest import SCENARIO
from experiments import recording
from twin.engine import TwinEngine

DT = 1.0  # virtual seconds per tick
DEFAULT_SEED = 1234


def _engine(use_case: str, backend: str, clk: dict, seed: int) -> TwinEngine:
    return TwinEngine(use_case, edge_backend=backend, clock=lambda: clk["t"], seed=seed)


def _instrument(eng: TwinEngine) -> dict:
    """Wrap every edge's classifier to count decisions and estimate the prompt tokens each
    one costs. The estimate renders the *same* window prompt the SLM backend would send
    (common.prompts), so "tokens per decision" is comparable across backends and does not
    need a live model."""
    acc = {"decisions": 0, "prompt_tokens": 0}
    for edge in eng.edges:
        inner = edge.classify
        system_tokens = recording.est_tokens(prompts.edge_system_prompt(edge.cfg))

        def wrapped(latest, trends, rules_eff, cause_map, _inner=inner, _sys=system_tokens):
            acc["decisions"] += 1
            acc["prompt_tokens"] += _sys + recording.est_tokens(
                prompts.render_window(latest, trends, rules_eff, cause_map))
            return _inner(latest, trends, rules_eff, cause_map)

        edge.classify = wrapped
    return acc


def run_cell(use_case: str, machine: str, fault: str | None, severity: float, backend: str,
             seed: int, warm: int = 2, horizon: int = 4) -> dict:
    """One experiment cell. ``fault=None`` ⇒ a control cell (no fault injected)."""
    clk = {"t": 0.0}
    eng = _engine(use_case, backend, clk, seed)
    acc = _instrument(eng)
    t_wall = time.perf_counter()

    for _ in range(warm):                        # NORMAL baseline
        clk["t"] += DT
        eng.step_once()
    if fault is not None:
        eng.inject(machine, fault, severity=severity, onset="immediate")
    t_inject = clk["t"]

    ticks_to_diagnosis = None
    for _ in range(horizon):                     # let the chain react, one tick at a time
        clk["t"] += DT
        eng.step_once()
        if ticks_to_diagnosis is None and eng.get_state()["central"]["last_diagnosis"]:
            ticks_to_diagnosis = round(clk["t"] - t_inject, 3)

    s = eng.get_state()
    m = s["machines"][machine]
    return {
        "kind": "cell",
        "use_case": use_case,
        "backend": backend,
        "model": (eng.edges[0].cfg.get("model") if backend == "slm" else "rules"),
        "machine": machine,
        "fault": fault,
        "severity": severity,
        "fault_active": fault is not None,       # ground truth for precision/recall
        "state": m["edge_state"],
        "detected": m["scorecard"]["detected"],
        "escalated": s["metrics"]["escalations"] > 0,
        "cause_ok": m["scorecard"]["root_cause_correct"],
        "time_to_diagnosis_s": ticks_to_diagnosis,
        "decisions": acc["decisions"],
        "prompt_tokens": acc["prompt_tokens"],
        "wall_ms": round((time.perf_counter() - t_wall) * 1000, 1),
    }


def run_correlation(use_case: str, backend: str, seed: int,
                    warm: int = 2, horizon: int = 5) -> dict:
    clk = {"t": 0.0}
    eng = _engine(use_case, backend, clk, seed)
    t_wall = time.perf_counter()
    machines = list(eng.sims)
    for _ in range(warm):
        clk["t"] += DT
        eng.step_once()
    for mach in machines:
        eng.inject(mach, SCENARIO[mach][0], severity=SCENARIO[mach][2], onset="immediate")
    for _ in range(horizon):
        clk["t"] += DT
        eng.step_once()
    diag = eng.get_state()["central"]["last_diagnosis"] or {}
    return {"kind": "correlation", "use_case": use_case, "backend": backend,
            "scope": diag.get("scope"), "devices": diag.get("correlated_devices"),
            "severity_note": "both machines at anomaly severity",
            "wall_ms": round((time.perf_counter() - t_wall) * 1000, 1)}


def _mark(b: bool) -> str:
    return "✓" if b else "·"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--use-case", default="factory", choices=["factory", "home"])
    ap.add_argument("--backends", default="rules", help="comma list: rules,slm")
    ap.add_argument("--severities", default="0.1,0.2,0.3,0.5,0.7,1.0")
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED,
                    help="base simulator seed — pins the run (default %(default)s)")
    ap.add_argument("--results-root", default=recording.RESULTS_ROOT)
    ap.add_argument("--results-name", default=None,
                    help="results subdirectory (default: a UTC timestamp)")
    ap.add_argument("--no-record", action="store_true", help="print only, write nothing")
    args = ap.parse_args()

    backends = [b.strip() for b in args.backends.split(",") if b.strip()]
    sevs = [float(x) for x in args.severities.split(",")]

    # Discover the use case's machines + their faults (from the shared SCENARIO table).
    probe = TwinEngine(args.use_case, clock=lambda: 0.0, seed=args.seed)
    machines = list(probe.sims)

    scenario = {"use_case": args.use_case, "backends": backends, "severities": sevs,
                "machines": machines, "faults": {m: SCENARIO[m][0] for m in machines},
                "seed": args.seed, "dt_s": DT, "warm_ticks": 2, "horizon_ticks": 4}
    rec = (None if args.no_record else
           recording.RunRecorder(scenario, root=args.results_root, name=args.results_name))

    print(f"# Experiment report — use case: {args.use_case}")
    print(f"backends: {backends} · severities: {sevs} · seed: {args.seed}\n")

    for backend in backends:
        print(f"## Sensitivity sweep — backend: {backend}")
        print("(state @ horizon · esc=escalated · cause=root-cause matched truth)\n")
        for machine in machines:
            fault = SCENARIO[machine][0]
            header = " | ".join(f"sev {s}" for s in sevs)
            print(f"### {machine} — {fault}")
            print(f"| metric | {header} |")
            print("|" + "---|" * (len(sevs) + 1))
            cells = [run_cell(args.use_case, machine, fault, s, backend, args.seed)
                     for s in sevs]
            control = run_cell(args.use_case, machine, None, 0.0, backend, args.seed)
            if rec:
                for c in cells + [control]:
                    rec.record(**c)
            print("| state | " + " | ".join(c["state"] for c in cells) + " |")
            print("| escalated | " + " | ".join(_mark(c["escalated"]) for c in cells) + " |")
            print("| cause ok | " + " | ".join(_mark(c["cause_ok"]) for c in cells) + " |")
            anomaly_at = next((s for s, c in zip(sevs, cells) if c["state"] == "ANOMALY"), None)
            print(f"\n_detection threshold (first ANOMALY): "
                  f"{anomaly_at if anomaly_at is not None else 'not reached'}_")
            print(f"_control cell (no fault): state={control['state']}, "
                  f"escalated={_mark(control['escalated'])}_\n")

        corr = run_correlation(args.use_case, backend, args.seed)
        if rec:
            rec.record(**corr)
        print(f"## Correlation — backend: {backend}")
        print(f"injected both machines → scope=**{corr['scope']}**, "
              f"devices={corr['devices']}\n")

    if rec:
        rec.close()
        print(f"_results written to `{rec.dir}` — render with "
              f"`python -m experiments.report {rec.dir}`_")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
