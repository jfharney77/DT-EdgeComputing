"""Render a recorded experiment run as a Markdown report (spec 2026-09-11 #1).

``experiments/run_scenarios.py`` writes ``manifest.json`` + ``raw.jsonl`` into a results
directory; this reads that pair back and emits the table README quotes — escalation
precision/recall, mean time-to-diagnosis, and prompt tokens per decision, per model — plus
the per-machine detection thresholds.

The output is deterministic: nothing but the recorded records goes into it, and timing
fields (``wall_ms``, ``created_utc``) are deliberately excluded, so two runs on the same
seed render byte-for-byte identical reports.

  python -m experiments.report experiments/results/baseline
  python -m experiments.report experiments/results/baseline --diff experiments/results/2026-...
"""
from __future__ import annotations

import argparse
import sys

from experiments import recording


def _pct(num: float, den: float) -> str:
    return "—" if not den else f"{100.0 * num / den:.1f}%"


def _mean(vals: list) -> str:
    vals = [v for v in vals if v is not None]
    return "—" if not vals else f"{sum(vals) / len(vals):.1f}s"


def per_model(cells: list[dict]) -> list[dict]:
    """Aggregate the sweep + control cells into one row per (backend, model)."""
    rows: dict[tuple, dict] = {}
    for c in cells:
        key = (c["backend"], c.get("model", "rules"))
        r = rows.setdefault(key, {"backend": key[0], "model": key[1], "tp": 0, "fp": 0,
                                  "fn": 0, "tn": 0, "ttd": [], "tokens": 0, "decisions": 0})
        esc, truth = bool(c["escalated"]), bool(c["fault_active"])
        r["tp" if (esc and truth) else "fp" if esc else "fn" if truth else "tn"] += 1
        r["ttd"].append(c.get("time_to_diagnosis_s"))
        r["tokens"] += c.get("prompt_tokens", 0)
        r["decisions"] += c.get("decisions", 0)
    return [rows[k] for k in sorted(rows)]


def thresholds(cells: list[dict]) -> list[tuple]:
    """Lowest severity at which each (backend, machine) reaches ANOMALY."""
    best: dict[tuple, float | None] = {}
    for c in sorted(cells, key=lambda c: c["severity"]):
        if not c["fault_active"]:
            continue
        key = (c["backend"], c["machine"], c["fault"])
        best.setdefault(key, None)
        if c["state"] == "ANOMALY" and best[key] is None:
            best[key] = c["severity"]
    return [(k, best[k]) for k in sorted(best)]


def render(manifest: dict, records: list[dict]) -> str:
    cells = [r for r in records if r.get("kind") == "cell"]
    corrs = [r for r in records if r.get("kind") == "correlation"]
    sc = manifest.get("scenario", {})
    out = []
    out.append(f"### Benchmark — use case `{sc.get('use_case')}`, seed `{sc.get('seed')}`")
    out.append("")
    out.append(f"Commit `{manifest.get('git_sha', '')[:12]}`"
               f"{' (dirty)' if manifest.get('git_dirty') else ''} · "
               f"{len(cells)} cells · severities {sc.get('severities')}")
    out.append("")
    out.append("| backend | model | escalation precision | recall | "
               "mean time-to-diagnosis | prompt tokens/decision |")
    out.append("|---|---|---|---|---|---|")
    for r in per_model(cells):
        out.append(
            f"| {r['backend']} | {r['model']} | {_pct(r['tp'], r['tp'] + r['fp'])} "
            f"| {_pct(r['tp'], r['tp'] + r['fn'])} | {_mean(r['ttd'])} "
            f"| {r['tokens'] // r['decisions'] if r['decisions'] else '—'} |")
    out.append("")
    out.append("| backend | machine | fault | detection threshold |")
    out.append("|---|---|---|---|")
    for (backend, machine, fault), sev in thresholds(cells):
        out.append(f"| {backend} | {machine} | {fault} | "
                   f"{sev if sev is not None else 'not reached'} |")
    if corrs:
        out.append("")
        out.append("| backend | correlation scope | devices |")
        out.append("|---|---|---|")
        for c in corrs:
            out.append(f"| {c['backend']} | {c.get('scope')} | "
                       f"{', '.join(c.get('devices') or []) or '—'} |")
    out.append("")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("results_dir")
    ap.add_argument("--diff", metavar="OTHER_DIR",
                    help="compare against another run, ignoring timing fields")
    args = ap.parse_args()

    manifest, records = recording.load_run(args.results_dir)
    if args.diff:
        other_m, other_r = recording.load_run(args.diff)
        a = recording.strip_timing({"m": manifest, "r": records})
        b = recording.strip_timing({"m": other_m, "r": other_r})
        if a == b:
            print(f"identical (ignoring {', '.join(recording.TIMING_FIELDS)})")
            return 0
        print("runs DIFFER outside timing fields", file=sys.stderr)
        return 1

    print(render(manifest, records), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
