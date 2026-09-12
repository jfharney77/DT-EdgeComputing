"""Run recording — pin every experiment result to a commit, a model, and a seed (spec 2026-09-11 #1).

An experiment that can't be re-derived later is an anecdote. Every harness run writes one
directory under ``experiments/results/`` containing:

  * ``manifest.json`` — git SHA (+ dirty flag), Ollama model digests, seed, and the exact
    scenario configuration (use case, backends, severities, horizons).
  * ``raw.jsonl``     — one JSON record per experiment cell, in run order.

``experiments/report.py`` reads that pair back and renders the Markdown table. Pure stdlib.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

RESULTS_ROOT = "experiments/results"
MANIFEST_NAME = "manifest.json"
RAW_NAME = "raw.jsonl"

# Manifest keys whose values legitimately change between two identical-seed runs. The
# report never prints them and `report.py --diff` ignores them.
TIMING_FIELDS = ("created_utc", "wall_ms", "wall_s", "duration_s")


def _git(*args: str) -> str:
    try:
        return subprocess.run(("git", *args), capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def git_sha() -> str:
    return _git("rev-parse", "HEAD") or "unknown"


def git_dirty() -> bool:
    return bool(_git("status", "--porcelain"))


def ollama_digests(host: str | None = None, timeout: float = 3.0) -> dict:
    """``{model_name: digest}`` for every installed Ollama model; ``{}`` if unreachable.

    Pins the *weights* a run used, not just the tag — ``llama3.2:latest`` moves.
    """
    if host is None:
        from common import ollama  # local import: keeps recording usable without a model
        host = ollama.default_host()
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return {}
    return {m["name"]: m.get("digest", "") for m in data.get("models", [])}


def utc_stamp() -> str:
    """Directory-safe UTC timestamp, e.g. ``2026-09-11T14-03-22Z``."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")


class RunRecorder:
    """Writes ``manifest.json`` + ``raw.jsonl`` into ``<root>/<name>``."""

    def __init__(self, scenario: dict, root: str = RESULTS_ROOT, name: str | None = None,
                 collect_digests: bool = True):
        self.dir = os.path.join(root, name or utc_stamp())
        os.makedirs(self.dir, exist_ok=True)
        self.manifest = {
            "tool": "experiments.run_scenarios",
            "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "git_sha": git_sha(),
            "git_dirty": git_dirty(),
            "python": platform.python_version(),
            "seed": scenario.get("seed"),
            "scenario": scenario,
            "ollama_models": ollama_digests() if collect_digests else {},
        }
        self._raw = open(os.path.join(self.dir, RAW_NAME), "w", encoding="utf-8")

    def record(self, **fields) -> None:
        self._raw.write(json.dumps(fields, sort_keys=True) + "\n")

    def close(self) -> None:
        self._raw.close()
        with open(os.path.join(self.dir, MANIFEST_NAME), "w", encoding="utf-8") as fh:
            json.dump(self.manifest, fh, indent=2, sort_keys=True)
            fh.write("\n")

    def __enter__(self) -> "RunRecorder":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def load_run(results_dir: str) -> tuple[dict, list[dict]]:
    """Read back a results directory as ``(manifest, records)``."""
    with open(os.path.join(results_dir, MANIFEST_NAME), "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    records = []
    with open(os.path.join(results_dir, RAW_NAME), "r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                records.append(json.loads(line))
    return manifest, records


def strip_timing(obj):
    """Recursively drop timing-only fields, so two same-seed runs compare equal."""
    if isinstance(obj, dict):
        return {k: strip_timing(v) for k, v in obj.items() if k not in TIMING_FIELDS}
    if isinstance(obj, list):
        return [strip_timing(v) for v in obj]
    return obj


def est_tokens(text: str) -> int:
    """Cheap, deterministic token estimate (~4 chars/token) — we want a number that is
    reproducible across machines, not a tokenizer-exact one."""
    return (len(text) + 3) // 4


if __name__ == "__main__":  # tiny introspection helper
    print(json.dumps({"git_sha": git_sha(), "dirty": git_dirty(),
                      "models": ollama_digests()}, indent=2))
    sys.exit(0)
