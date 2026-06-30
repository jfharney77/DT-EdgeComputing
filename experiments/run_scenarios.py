"""Experiment harness — detection-sensitivity sweep + correlation (Phase 7, spec 06).

Runs the whole twin in-process on a **virtual clock** (fast + deterministic, no broker, no
sleeping) over a battery of scenarios and prints a scorecard report you can use to tune
thresholds/prompts and to compare backends (rules vs. an Ollama SLM):

  * Sensitivity sweep — for each machine, inject its fault at a range of severities and
    report the resulting edge state, whether it escalated, and whether the central's
    root-cause matched ground truth. The lowest severity that reaches ANOMALY is the
    detection threshold (lower = more sensitive).
  * Correlation — inject both machines together and confirm the central produces one
    line-wide diagnosis naming both.

  python -m experiments.run_scenarios --use-case factory
  python -m experiments.run_scenarios --use-case factory --backends rules,slm --severities 0.2,0.5,1.0
"""
from __future__ import annotations

import argparse

from edge.selftest import SCENARIO
from twin.engine import TwinEngine

DT = 1.0  # virtual seconds per tick


def _engine(use_case: str, backend: str, clk: dict) -> TwinEngine:
    return TwinEngine(use_case, edge_backend=backend, clock=lambda: clk["t"])


def _step(eng: TwinEngine, clk: dict, n: int) -> None:
    for _ in range(n):
        clk["t"] += DT
        eng.step_once()


def run_cell(use_case: str, machine: str, fault: str, severity: float, backend: str,
             warm: int = 2, horizon: int = 4) -> dict:
    clk = {"t": 0.0}
    eng = _engine(use_case, backend, clk)
    _step(eng, clk, warm)                       # NORMAL baseline
    eng.inject(machine, fault, severity=severity, onset="immediate")
    _step(eng, clk, horizon)                     # let the chain react
    s = eng.get_state()
    m = s["machines"][machine]
    return {
        "state": m["edge_state"],
        "detected": m["scorecard"]["detected"],
        "escalated": s["metrics"]["escalations"] > 0,
        "cause_ok": m["scorecard"]["root_cause_correct"],
    }


def run_correlation(use_case: str, backend: str, warm: int = 2, horizon: int = 5) -> dict:
    clk = {"t": 0.0}
    eng = _engine(use_case, backend, clk)
    machines = list(eng.sims)
    _step(eng, clk, warm)
    for mach in machines:
        eng.inject(mach, SCENARIO[mach][0], severity=SCENARIO[mach][2], onset="immediate")
    _step(eng, clk, horizon)
    diag = eng.get_state()["central"]["last_diagnosis"] or {}
    return {"scope": diag.get("scope"), "devices": diag.get("correlated_devices"),
            "severity_note": "both machines at anomaly severity"}


def _mark(b: bool) -> str:
    return "✓" if b else "·"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--use-case", default="factory", choices=["factory", "home"])
    ap.add_argument("--backends", default="rules", help="comma list: rules,slm")
    ap.add_argument("--severities", default="0.1,0.2,0.3,0.5,0.7,1.0")
    args = ap.parse_args()

    backends = [b.strip() for b in args.backends.split(",") if b.strip()]
    sevs = [float(x) for x in args.severities.split(",")]

    # Discover the use case's machines + their faults (from the shared SCENARIO table).
    probe = TwinEngine(args.use_case, clock=lambda: 0.0)
    machines = list(probe.sims)

    print(f"# Experiment report — use case: {args.use_case}")
    print(f"backends: {backends} · severities: {sevs}\n")

    for backend in backends:
        print(f"## Sensitivity sweep — backend: {backend}")
        print("(state @ horizon · esc=escalated · cause=root-cause matched truth)\n")
        for machine in machines:
            fault = SCENARIO[machine][0]
            header = " | ".join(f"sev {s}" for s in sevs)
            print(f"### {machine} — {fault}")
            print(f"| metric | {header} |")
            print("|" + "---|" * (len(sevs) + 1))
            cells = [run_cell(args.use_case, machine, fault, s, backend) for s in sevs]
            print("| state | " + " | ".join(c["state"] for c in cells) + " |")
            print("| escalated | " + " | ".join(_mark(c["escalated"]) for c in cells) + " |")
            print("| cause ok | " + " | ".join(_mark(c["cause_ok"]) for c in cells) + " |")
            anomaly_at = next((s for s, c in zip(sevs, cells) if c["state"] == "ANOMALY"), None)
            print(f"\n_detection threshold (first ANOMALY): "
                  f"{anomaly_at if anomaly_at is not None else 'not reached'}_\n")

        corr = run_correlation(args.use_case, backend)
        print(f"## Correlation — backend: {backend}")
        print(f"injected both machines → scope=**{corr['scope']}**, "
              f"devices={corr['devices']}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
