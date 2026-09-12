"""MQTT payload contracts (improvement spec 2026-09-11 #3).

Three guarantees:
  1. every contract in ``common/messages.py`` round-trips through the wire shape;
  2. ``common/bus.py`` rejects an unknown ``schema_version`` and a contract violation,
     loudly, on the way in;
  3. the JSON schema of every contract matches a checked-in snapshot — so renaming a
     field fails **exactly one** test, with a message naming the field.

Refresh the snapshot deliberately (and review the diff) with:
    python -m tests.test_message_contracts --update-snapshot
"""
from __future__ import annotations

import json
import pathlib

import pytest

from common import bus, messages

SNAPSHOT = pathlib.Path(__file__).parent / "snapshots" / "message_schemas.json"

SAMPLES = {
    "telemetry": {
        "schema_version": 1, "device_id": "edge-01", "machine": "cnc_mill",
        "ts": "2026-09-11T00:00:00.000Z", "sensors": {"vibration": 1.2}, "workload": 0.5,
        "_ground_truth": {"active_fault": "bearing_wear", "severity": 0.9},
    },
    "status": {
        "schema_version": 1, "device_id": "edge-01", "machine": "cnc_mill",
        "ts": "2026-09-11T00:00:00.000Z", "state": "ANOMALY", "confidence": 0.8,
        "summary": "vibration high", "active_thresholds": {"vibration": 3.5},
        "load_shed": False, "degraded": False,
    },
    "escalation": {
        "schema_version": 1, "msg_id": "m-1", "device_id": "edge-01", "machine": "cnc_mill",
        "ts": "2026-09-11T00:00:00.000Z",
        "triage": {"state": "ANOMALY", "confidence": 0.8, "summary": "s",
                   "suspected_cause": "bearing defect"},
        "active_thresholds": {"vibration": 3.5},
        "baseline_thresholds": {"vibration": {"alarm": 3.5, "direction": "high"}},
        "implicated": {"sensor": "vibration", "value": 4.1, "alarm": 3.5,
                       "direction": "high"},
        "telemetry_snapshot": [{"vibration": 4.1}],
    },
    "control_push": {
        "schema_version": 1, "from": "central-01", "ts": "2026-09-11T00:00:00.000Z",
        "ack_of": "m-1", "threshold_updates": {"vibration": 3.0}, "ttl_s": 300.0,
        "instruction": "Inspect cnc_mill.",
    },
    "peer": {
        "schema_version": 1, "from": "edge-01", "machine": "cnc_mill",
        "ts": "2026-09-11T00:00:00.000Z", "state": "ANOMALY", "note": "bearing defect",
    },
    "degraded": {
        "schema_version": 1, "device_id": "edge-01", "machine": "cnc_mill",
        "ts": "2026-09-11T00:00:00.000Z", "degraded": True,
        "reason": "deadline 8s exceeded (8.4s)", "consecutive_failures": 3,
        "tier": "rules",
    },
    "diagnosis": {
        "schema_version": 1, "from": "central-01", "ts": "2026-09-11T00:00:00.000Z",
        "ack_of": "m-1", "trigger_device": "edge-01",
        "diagnosis": {"root_cause": "bearing defect", "scope": "single_machine"},
    },
    "sim_control": {
        "schema_version": 1, "action": "inject", "fault": "bearing_wear",
        "severity": 0.6, "onset": "immediate", "duration_s": 120.0,
    },
}


def test_every_contract_has_a_sample():
    assert set(SAMPLES) == set(messages.REGISTRY), "add a sample for every contract"


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_round_trip(name):
    model = messages.REGISTRY[name]
    parsed = model.from_payload(SAMPLES[name])
    assert parsed.to_payload() == SAMPLES[name], f"{name} does not round-trip"


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_bus_consume_accepts_the_sample(name):
    assert bus.consume(SAMPLES[name], messages.REGISTRY[name]) is not None


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_bus_consume_rejects_an_unknown_schema_version(name):
    payload = dict(SAMPLES[name], schema_version=99)
    assert bus.consume(payload, messages.REGISTRY[name]) is None


def test_bus_consume_rejects_a_contract_violation():
    broken = dict(SAMPLES["escalation"])
    broken.pop("msg_id")
    assert bus.consume(broken, messages.Escalation) is None
    assert bus.consume({"...": 1}, messages.Telemetry) is None
    assert bus.consume("not a dict", messages.Telemetry) is None


def test_control_push_keeps_an_explicit_revert():
    """`{sensor: null}` is the edge's explicit-revert signal (spec 16 R1) — it must survive
    serialisation, not be dropped as an unset optional."""
    push = messages.ControlPush(**{"from": "c", "ts": "t",
                                   "threshold_updates": {"vibration": None}})
    assert push.to_payload()["threshold_updates"] == {"vibration": None}


def test_json_schema_matches_the_snapshot():
    current = messages.json_schemas()
    assert SNAPSHOT.exists(), "snapshot missing — run with --update-snapshot"
    stored = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert current == stored, (
        "MQTT payload contracts changed. If that is intentional, review the diff and "
        "refresh it: python -m tests.test_message_contracts --update-snapshot")


def _update_snapshot() -> None:
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(messages.json_schemas(), indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
    print(f"snapshot written to {SNAPSHOT}")


if __name__ == "__main__":
    import sys
    if "--update-snapshot" in sys.argv:
        _update_snapshot()
    else:
        print(__doc__)


# ------------------------------------------------------- the spec's structural guarantee
_PRODUCER_DIRS = ("sim", "edge", "central", "twin", "common", "experiments", "finetune")
_ALLOWED = {"common/messages.py"}   # the one place a payload shape is spelled out


def test_no_module_hand_rolls_a_bus_payload():
    """'No module constructs an MQTT payload as a raw dict' — enforced by scanning for the
    envelope key outside the contracts module."""
    root = pathlib.Path(__file__).resolve().parent.parent
    offenders = []
    for d in _PRODUCER_DIRS:
        for path in sorted((root / d).rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            if rel in _ALLOWED:
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if '"schema_version"' in line and ":" in line.split('"schema_version"')[1]:
                    offenders.append(f"{rel}:{n}: {line.strip()}")
    assert not offenders, ("these build a bus payload by hand — use common.messages + "
                           "common.bus instead:\n  " + "\n  ".join(offenders))
