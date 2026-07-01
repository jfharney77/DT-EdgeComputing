"""Central diagnoser (spec 11 / spec 03): single vs correlated + schema coerce."""
from central import llm
from common import diagnosis

REL = {"shared_coolant_loop": ["cnc_mill", "hydraulic_pump"]}


def _esc(dev, machine, sensor, alarm, direction="high"):
    return {"device_id": dev, "machine": machine, "ts": "t",
            "triage": {"state": "ANOMALY", "confidence": 0.7,
                       "suspected_cause": f"{sensor} fault", "summary": "s"},
            "implicated": {"sensor": sensor, "value": alarm * 1.1,
                           "alarm": alarm, "direction": direction}}


def test_single_machine_diagnosis_and_threshold_tighten():
    d = llm.rule_diagnose(_esc("edge-01", "cnc_mill", "vibration", 3.5), [], REL)
    assert d["scope"] == "single_machine"
    assert d["threshold_updates"]["edge-01"]["vibration"] < 3.5   # tightened (high)


def test_line_wide_when_shared_subsystem():
    trig = _esc("edge-01", "cnc_mill", "vibration", 3.5)
    other = _esc("edge-02", "hydraulic_pump", "flow_rate", 27, "low")
    d = llm.rule_diagnose(trig, [other], REL)
    assert d["scope"] == "line_wide"
    assert set(d["correlated_devices"]) >= {"edge-01", "edge-02"}
    assert d["severity"] == "high"


def test_unrelated_machines_stay_single():
    trig = _esc("edge-01", "cnc_mill", "vibration", 3.5)
    other = _esc("edge-x", "unrelated_machine", "x", 1.0)
    assert llm.rule_diagnose(trig, [other], REL)["scope"] == "single_machine"


def test_diagnosis_coerce():
    assert diagnosis.coerce('{"scope":"single_machine"}', ["edge-01"])["scope"] == "single_machine"
    assert diagnosis.coerce('{"scope":"nope"}', []) is None
    assert diagnosis.coerce("not json", []) is None
