"""Startup config validation (spec 16, R5).

YAML typos used to surface as a `KeyError` (or a `StatisticsError`) deep inside a handler
at runtime. These checks fail fast, at load time, with a message that names the file's
problem. Pure stdlib — deliberately not jsonschema; the configs are small and the errors
should read like a lint, not a traceback.

  check_edge(cfg)               edge-agent YAML (device_id/machine/root/rules shape)
  check_sim(cfg)                simulator YAML (device_id/machine/sensors shape)
  check_pair(edge_cfg, sim_cfg) cross-check: every edge rule names a sensor the sim emits

Entrypoints that know both halves (selftests, TwinEngine, finetune export) call
`check_pair`; single-sided runners call their own check.
"""
from __future__ import annotations


class ConfigError(ValueError):
    """A config file is malformed — message says what and where."""


def _require(cfg: dict, keys: tuple, what: str) -> None:
    missing = [k for k in keys if k not in cfg]
    if missing:
        raise ConfigError(f"{what} config is missing required key(s): {', '.join(missing)}")


def check_edge(cfg: dict) -> dict:
    """Validate an edge-agent config; returns it for chaining."""
    _require(cfg, ("device_id", "machine", "root", "rules"), "edge")
    rules = cfg["rules"]
    if not isinstance(rules, dict) or not rules:
        raise ConfigError(f"edge {cfg['device_id']}: 'rules' must be a non-empty mapping")
    for s, r in rules.items():
        if not isinstance(r, dict):
            raise ConfigError(f"edge {cfg['device_id']}: rule '{s}' must be a mapping")
        _require(r, ("direction", "warn", "alarm"), f"edge {cfg['device_id']} rule '{s}'")
        d = r["direction"]
        if d not in ("high", "low"):
            raise ConfigError(f"edge {cfg['device_id']}: rule '{s}' direction must be "
                              f"'high' or 'low', got {d!r}")
        warn, alarm = r["warn"], r["alarm"]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (warn, alarm)):
            raise ConfigError(f"edge {cfg['device_id']}: rule '{s}' warn/alarm must be numbers")
        if d == "high" and warn > alarm:
            raise ConfigError(f"edge {cfg['device_id']}: rule '{s}' has warn ({warn}) above "
                              f"alarm ({alarm}) for direction 'high'")
        if d == "low" and warn < alarm:
            raise ConfigError(f"edge {cfg['device_id']}: rule '{s}' has warn ({warn}) below "
                              f"alarm ({alarm}) for direction 'low'")
    return cfg


def check_sim(cfg: dict) -> dict:
    """Validate a simulator config; returns it for chaining."""
    _require(cfg, ("device_id", "machine", "sensors"), "sim")
    sensors = cfg["sensors"]
    if not isinstance(sensors, dict) or not sensors:
        raise ConfigError(f"sim {cfg['device_id']}: 'sensors' must be a non-empty mapping")
    for s, sc in sensors.items():
        if not isinstance(sc, dict) or "baseline" not in sc:
            raise ConfigError(f"sim {cfg['device_id']}: sensor '{s}' needs a 'baseline'")
    return cfg


def check_pair(edge_cfg: dict, sim_cfg: dict) -> None:
    """Cross-check a paired edge + sim config: the edge's rules (and the classifier's
    trend window) only work over sensors the simulator actually emits."""
    check_edge(edge_cfg)
    check_sim(sim_cfg)
    if edge_cfg["machine"] != sim_cfg["machine"]:
        raise ConfigError(f"pair mismatch: edge {edge_cfg['device_id']} is for machine "
                          f"'{edge_cfg['machine']}' but sim {sim_cfg['device_id']} simulates "
                          f"'{sim_cfg['machine']}'")
    missing = sorted(set(edge_cfg["rules"]) - set(sim_cfg["sensors"]))
    if missing:
        raise ConfigError(f"edge {edge_cfg['device_id']}: rule sensor(s) not emitted by sim "
                          f"{sim_cfg['device_id']}: {', '.join(missing)}")
