"""Evaluation harness — base vs. tuned on held-out twin runs (spec 07, R5/R6).

Runs one or more Ollama models over an asset's **held-out test split** (never trained on)
and reports the spec-07 scorecard: escalation precision/recall vs. ground truth, false-alarm
rate, JSON-validity rate, local-resolution rate, exact-state accuracy, and latency. Use it
to decide whether a tuned adapter beats the base model before promotion (R6).

  python -m finetune.evaluate --asset cnc_mill --models llama3.2
  python -m finetune.evaluate --asset cnc_mill --models llama3.2,cnc_mill-triage --limit 60

Needs Ollama reachable; the test JSONL comes from finetune.export_dataset.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time

from common import ollama, verdict as verdict_mod


def _is_positive(verdict: dict) -> bool:
    """Escalation-positive = the model wants central attention."""
    return bool(verdict.get("recommend_escalate") or verdict.get("state") == "ANOMALY")


def evaluate_model(model: str, host: str, examples: list[dict], timeout: float) -> dict:
    tp = fp = fn = tn = valid = exact = 0
    times: list[float] = []
    # warmup (model load) — untimed
    try:
        ollama.chat(host, model, examples[0]["messages"][:2], timeout)
    except Exception as exc:
        return {"model": model, "error": f"{type(exc).__name__}: {exc}"}

    for ex in examples:
        msgs = ex["messages"]
        gold = json.loads(msgs[-1]["content"])
        t0 = time.perf_counter()
        try:
            raw = ollama.chat(host, model, msgs[:2], timeout)
        except Exception as exc:
            return {"model": model, "error": f"{type(exc).__name__}: {exc}"}
        times.append(time.perf_counter() - t0)

        pred = verdict_mod.coerce(raw)
        if pred is None:
            # invalid JSON counts as a miss on whatever gold expected
            pred = {"state": "NORMAL", "recommend_escalate": False}
        else:
            valid += 1
        if pred.get("state") == gold["state"]:
            exact += 1

        gold_pos, pred_pos = _is_positive(gold), _is_positive(pred)
        if gold_pos and pred_pos:
            tp += 1
        elif gold_pos and not pred_pos:
            fn += 1
        elif not gold_pos and pred_pos:
            fp += 1
        else:
            tn += 1

    n = len(examples)
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    negatives = fp + tn
    return {
        "model": model, "n": n,
        "json_valid": round(valid / n, 3),
        "state_acc": round(exact / n, 3),
        "precision": round(precision, 3),
        "recall": round(recall, 3),
        "false_alarm": round(fp / negatives, 3) if negatives else 0.0,
        "local_resolution": round(tn / negatives, 3) if negatives else 1.0,
        "avg_latency_s": round(statistics.mean(times), 2),
    }


def _promotion_verdict(base: dict, tuned: dict) -> list[str]:
    """R5 pass conditions: tuned ≥ base on precision/recall/json/local-resolution and
    ≤ base on false-alarm."""
    checks = [
        ("precision ≥ base", tuned["precision"] >= base["precision"]),
        ("recall ≥ base", tuned["recall"] >= base["recall"]),
        ("false-alarm ≤ base", tuned["false_alarm"] <= base["false_alarm"]),
        ("json-validity ≥ base", tuned["json_valid"] >= base["json_valid"]),
        ("local-resolution ≥ base", tuned["local_resolution"] >= base["local_resolution"]),
    ]
    return [f"{'✓' if ok else '✗'} {name}" for name, ok in checks]


def main() -> int:
    ap = argparse.ArgumentParser(description="Evaluate models on held-out twin test data")
    ap.add_argument("--asset", required=True, help="e.g. cnc_mill (reads finetune/data/{asset}.test.jsonl)")
    ap.add_argument("--models", required=True, help="comma list; first is treated as the base")
    ap.add_argument("--data-dir", default="finetune/data")
    ap.add_argument("--limit", type=int, default=0, help="cap examples (0 = all; Ollama is slow)")
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args()

    path = f"{args.data_dir}/{args.asset}.test.jsonl"
    with open(path, "r", encoding="utf-8") as fh:
        examples = [json.loads(l) for l in fh if l.strip()]
    if args.limit:
        # keep class balance-ish by striding through the file
        step = max(1, len(examples) // args.limit)
        examples = examples[::step][:args.limit]

    host = ollama.default_host()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    print(f"# Fine-tuning evaluation — asset: {args.asset}  ({len(examples)} held-out examples)")
    print(f"Ollama: {host}\n")
    print("| model | json valid | state acc | precision | recall | false-alarm | local-res | latency |")
    print("|---|---|---|---|---|---|---|---|")

    results = []
    for m in models:
        r = evaluate_model(m, host, examples, args.timeout)
        results.append(r)
        if "error" in r:
            print(f"| {m} | _{r['error']}_ | | | | | | |")
        else:
            print(f"| {r['model']} | {r['json_valid']} | {r['state_acc']} | {r['precision']} "
                  f"| {r['recall']} | {r['false_alarm']} | {r['local_resolution']} | {r['avg_latency_s']}s |")

    ok = [r for r in results if "error" not in r]
    if len(ok) >= 2:
        base, tuned = ok[0], ok[1]
        print(f"\n## Promotion check — {tuned['model']} vs base {base['model']} (spec 07 R6)")
        for line in _promotion_verdict(base, tuned):
            print(f"- {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
