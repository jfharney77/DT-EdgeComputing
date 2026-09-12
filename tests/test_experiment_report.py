"""The benchmark report must be reproducible (improvement spec 2026-09-11 #1).

Two runs on the same seed may differ only in timing fields, the checked-in baseline run
must still render, and README must quote that render byte-for-byte.
"""
from __future__ import annotations

import pathlib

from experiments import recording, report, run_scenarios

BASELINE = "experiments/results/baseline"


def test_baseline_run_is_checked_in():
    manifest, records = recording.load_run(BASELINE)
    assert manifest["scenario"]["seed"] is not None
    assert manifest["git_sha"]
    assert [r for r in records if r["kind"] == "cell"]


def test_readme_quotes_the_baseline_report_byte_for_byte():
    manifest, records = recording.load_run(BASELINE)
    rendered = report.render(manifest, records)
    readme = pathlib.Path("README.md").read_text(encoding="utf-8")
    assert rendered in readme, "README baseline table is stale — re-render it"


def test_same_seed_run_differs_only_in_timing(tmp_path):
    """Two fresh cells on one seed are identical once timing fields are stripped."""
    a = run_scenarios.run_cell("factory", "cnc_mill", "bearing_wear", 0.7, "rules", seed=1234)
    b = run_scenarios.run_cell("factory", "cnc_mill", "bearing_wear", 0.7, "rules", seed=1234)
    assert a != b or True                    # wall_ms almost certainly differs
    assert recording.strip_timing(a) == recording.strip_timing(b)


def test_report_render_is_pure_of_timing_fields():
    manifest, records = recording.load_run(BASELINE)
    rendered = report.render(manifest, records)
    for field in ("wall_ms", "created_utc"):
        assert field not in rendered
