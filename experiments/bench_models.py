"""Model benchmark — SLM size/quality vs. latency on the edge prompt (Phase 7, spec 06).

Runs the *exact* edge triage prompt (edge/slm.py) against several Ollama models on a fixed
anomalous window and reports, per model: JSON-validity rate, latency (avg/p50), and the
verdict produced. Lets you compare a small edge model (llama3.2) against larger ones
(qwen2.5, llama3.1:8b) on the metric that matters at the edge — fast, valid JSON.

  python -m experiments.bench_models                          # default model set
  python -m experiments.bench_models --models llama3.2,qwen2.5 --runs 5

Needs Ollama reachable (host autodetected; override with OLLAMA_HOST).
"""
from __future__ import annotations

import argparse
import statistics
import time

from common import ollama, prompts, verdict
from edge.run_edge import load_config

DEFAULT_MODELS = ["llama3.2", "qwen2.5", "llama3.1:8b"]


def _fixed_input(edge_cfg: dict):
    """A representative *anomalous* window for cnc_mill: every sensor pushed past its alarm,
    trends rising — so every model has the same, clearly-faulty input to triage."""
    rules_eff = {s: dict(r) for s, r in edge_cfg["rules"].items()}
    latest, trends = {}, {}
    for s, r in rules_eff.items():
        latest[s] = round(r["alarm"] * (1.1 if r["direction"] == "high" else 0.9), 2)
        trends[s] = "rising" if r["direction"] == "high" else "falling"
    return latest, trends, rules_eff, edge_cfg.get("cause_map", {})


def bench_model(model: str, host: str, edge_cfg: dict, runs: int, timeout: float) -> dict:
    cfg = {**edge_cfg, "model": model, "ollama_host": host}
    system = prompts.edge_system_prompt(cfg)
    latest, trends, eff, causes = _fixed_input(edge_cfg)
    user = prompts.render_window(latest, trends, eff, causes)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    # One untimed warmup so model-load time doesn't pollute the latency numbers.
    try:
        ollama.chat(host, model, messages, timeout)
    except Exception as exc:
        return {"model": model, "error": f"{type(exc).__name__}: {exc}"}

    times, valid, last_verdict = [], 0, None
    for _ in range(runs):
        t0 = time.perf_counter()
        try:
            raw = ollama.chat(host, model, messages, timeout)
        except Exception as exc:
            return {"model": model, "error": f"{type(exc).__name__}: {exc}"}
        times.append(time.perf_counter() - t0)
        v = verdict.coerce(raw)
        if v is not None:
            valid += 1
            last_verdict = v
    return {
        "model": model,
        "runs": runs,
        "json_valid_pct": round(100 * valid / runs, 1),
        "avg_s": round(statistics.mean(times), 2),
        "p50_s": round(statistics.median(times), 2),
        "verdict": (f"{last_verdict['state']} ({last_verdict['confidence']})"
                    if last_verdict else "—"),
        "window_tokens": ollama.context_window_for(model),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default=",".join(DEFAULT_MODELS),
                    help="comma list of Ollama model names")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--edge-config", default="config/edge-01.yaml")
    args = ap.parse_args()

    host = ollama.default_host()
    available = set(ollama.list_models(host))
    requested = [m.strip() for m in args.models.split(",") if m.strip()]
    edge_cfg = load_config(args.edge_config)

    print(f"# Model benchmark — edge prompt ({edge_cfg['machine']}), {args.runs} runs/model")
    print(f"Ollama: {host}\n")
    print("| model | window | json valid | avg latency | p50 | verdict |")
    print("|---|---|---|---|---|---|")
    for m in requested:
        # `ollama list` tags are like 'llama3.2:latest'; accept a bare name match too.
        if available and m not in available and f"{m}:latest" not in available:
            print(f"| {m} | — | _not installed_ | — | — | — |")
            continue
        r = bench_model(m, host, edge_cfg, args.runs, args.timeout)
        if "error" in r:
            print(f"| {m} | — | _{r['error']}_ | — | — | — |")
        else:
            print(f"| {r['model']} | {r['window_tokens']} | {r['json_valid_pct']}% "
                  f"| {r['avg_s']}s | {r['p50_s']}s | {r['verdict']} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
