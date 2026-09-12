"""Scenario registry — one YAML file per domain (improvement spec 2026-09-11 #4).

The four USE_CASE*.md documents restated one architecture with different nouns and drifted
apart. The varying parts (devices, sensors, failure modes, escalation thresholds, prompt
framing, whether the fine-tune variant applies) now live in ``config/scenarios/<name>.yaml``,
and everything that used to hard-code a use-case list reads this module instead:

  * ``TwinEngine`` / ``twin.run_twin`` / ``central.selftest`` resolve device pairs;
  * the dashboard's use-case selector lists this directory (spec 08);
  * ``scripts/render_use_cases.py`` renders ``USE_CASES.md``;
  * every runner takes ``--scenario NAME`` instead of four config paths.

Adding a domain is one YAML file plus one narrative block inside it. Pure stdlib + pyyaml.
"""
from __future__ import annotations

import os

import yaml

SCENARIO_DIR = os.path.join("config", "scenarios")
LEGACY_REGISTRY = os.path.join("config", "usecases.yaml")


def _dir(scenario_dir: str | None = None) -> str:
    return scenario_dir or SCENARIO_DIR


def names(scenario_dir: str | None = None) -> list[str]:
    """Every scenario in the directory, sorted. This is what the selector UI lists."""
    d = _dir(scenario_dir)
    if not os.path.isdir(d):
        return sorted(_legacy().keys())
    return sorted(f[:-5] for f in os.listdir(d) if f.endswith(".yaml"))


def path_for(name: str, scenario_dir: str | None = None) -> str:
    return os.path.join(_dir(scenario_dir), f"{name}.yaml")


def load(name: str, scenario_dir: str | None = None) -> dict:
    """One scenario, with ``name`` filled in. Raises ``ValueError`` for an unknown name."""
    p = path_for(name, scenario_dir)
    if not os.path.exists(p):
        known = ", ".join(names(scenario_dir)) or "none"
        raise ValueError(f"unknown scenario '{name}' (have: {known})")
    with open(p, "r", encoding="utf-8") as fh:
        sc = yaml.safe_load(fh) or {}
    sc.setdefault("name", name)
    return sc


def load_all(scenario_dir: str | None = None) -> dict[str, dict]:
    return {n: load(n, scenario_dir) for n in names(scenario_dir)}


def _legacy() -> dict:
    """The pre-#4 ``config/usecases.yaml`` registry, kept as a fallback so a checkout
    without ``config/scenarios/`` still runs."""
    try:
        with open(LEGACY_REGISTRY, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except OSError:
        return {}


def registry(scenario_dir: str | None = None) -> dict[str, dict]:
    """The use-case registry in the shape the engine/dashboard already expect:
    ``{name: {label, root, blurb, devices: [{edge, sim}, ...]}}``."""
    d = _dir(scenario_dir)
    if not os.path.isdir(d):
        return _legacy()
    out = {}
    for n in names(scenario_dir):
        sc = load(n, scenario_dir)
        out[n] = {
            "label": sc.get("label", n),
            "root": sc["root"],
            "blurb": sc.get("blurb", ""),
            "devices": [{"edge": dv["edge"], "sim": dv["sim"]} for dv in sc["devices"]],
        }
    return out


def by_root(root: str, scenario_dir: str | None = None) -> dict:
    """The scenario whose topic root is ``root`` (central configs identify themselves that
    way, not by scenario name)."""
    for n in names(scenario_dir):
        sc = load(n, scenario_dir)
        if sc["root"] == root:
            return sc
    raise ValueError(f"no scenario with root={root!r} in {_dir(scenario_dir)}")


def sensors_for(dev: dict) -> list[str]:
    """The device's sensors, read from its sim config — never restated in the scenario file,
    so a rendered document cannot drift from the simulator."""
    with open(dev["sim"], "r", encoding="utf-8") as fh:
        return sorted((yaml.safe_load(fh) or {}).get("sensors", {}))


def failure_modes_for(dev: dict) -> list[str]:
    """The faults ``sim/faults.py`` declares for this device's machine."""
    from sim.faults import FAULTS

    return sorted(n for n, f in FAULTS.items() if f["machine"] == dev["machine"])


def describe(scenario: dict) -> list[dict]:
    """One resolved row per device: the scenario's own fields plus the derived lists.
    This is what the USE_CASES.md renderer and the dashboard tooltips consume."""
    return [{**dev,
             "sensors": sensors_for(dev),
             "failure_modes": failure_modes_for(dev)}
            for dev in scenario["devices"]]


def device(scenario: dict, key: str) -> dict:
    """Find a device in a scenario by ``device_id`` or ``machine``."""
    for dv in scenario["devices"]:
        if key in (dv.get("device_id"), dv.get("machine")):
            return dv
    have = ", ".join(f"{d.get('device_id')}/{d.get('machine')}" for d in scenario["devices"])
    raise ValueError(f"no device {key!r} in scenario {scenario['name']!r} (have: {have})")


def add_scenario_arg(ap, help_suffix: str = "") -> None:
    """Add the shared ``--scenario`` flag to an argparse parser."""
    ap.add_argument("--scenario", default=None,
                    help=f"scenario name from {SCENARIO_DIR}/ {help_suffix}".strip())
