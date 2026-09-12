"""Scenario files are the single source of truth for a domain (improvement spec #4).

The four USE_CASE*.md documents drifted because the same facts were written down in several
places. These tests make drift a failing build: the policy numbers a scenario quotes must
match the configs the code actually loads, and USE_CASES.md must be the current render.
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest
import yaml

from common import scenarios

REPO = pathlib.Path(__file__).resolve().parent.parent
NAMES = scenarios.names()


def _load(path: str) -> dict:
    with open(REPO / path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_there_is_at_least_one_scenario():
    assert NAMES, "config/scenarios/ is empty"


@pytest.mark.parametrize("name", NAMES)
def test_scenario_device_configs_exist_and_agree(name):
    sc = scenarios.load(name)
    for dv in sc["devices"]:
        edge, sim = _load(dv["edge"]), _load(dv["sim"])
        assert edge["device_id"] == dv["device_id"], f"{dv['edge']} device_id drifted"
        assert edge["machine"] == dv["machine"], f"{dv['edge']} machine drifted"
        assert sim["machine"] == dv["machine"], f"{dv['sim']} machine drifted"
        assert edge["root"] == sc["root"] and sim["publish_topic"].startswith(sc["root"])


@pytest.mark.parametrize("name", NAMES)
def test_scenario_policy_matches_the_configs(name):
    """A number quoted in the scenario file must be the number the code loads."""
    sc = scenarios.load(name)
    central = _load(sc["central"])
    e = sc["escalation"]
    assert central["correlation_window_s"] == e["correlation_window_s"]
    assert central.get("push_ttl_s", 300) == e["push_ttl_s"]
    assert central["device_id"] == sc["supervisor"]["device_id"]
    for dv in sc["devices"]:
        edge = _load(dv["edge"])
        assert edge["escalate_confidence_below"] == e["confidence_below"]
        assert edge["peer_cooldown_s"] == e["peer_cooldown_s"]
        assert edge["peer_reaction"] == sc["peer"]["reaction"]


@pytest.mark.parametrize("name", NAMES)
def test_scenario_image_exists(name):
    sc = scenarios.load(name)
    if sc.get("image"):
        assert (REPO / sc["image"]).exists(), f"{sc['image']} is missing"


def test_registry_shape_still_drives_the_engine():
    reg = scenarios.registry()
    assert set(reg) == set(NAMES)
    for case in reg.values():
        assert {"label", "root", "blurb", "devices"} <= set(case)
        assert all({"edge", "sim"} == set(d) for d in case["devices"])


def test_use_cases_md_is_the_current_render():
    r = subprocess.run([sys.executable, "scripts/render_use_cases.py", "--check"],
                       cwd=REPO, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr or r.stdout
