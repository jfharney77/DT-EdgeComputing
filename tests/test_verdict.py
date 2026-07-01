"""Verdict schema (spec 11 / spec 12) — the one edge-verdict definition."""
from common import verdict


def test_coerce_valid_string():
    v = verdict.coerce('{"state":"ANOMALY","confidence":0.8,"summary":"x",'
                       '"suspected_cause":"bearing","recommend_escalate":true}')
    assert v["state"] == "ANOMALY" and v["confidence"] == 0.8
    assert set(v) == set(verdict.KEYS)


def test_coerce_clamps_and_defaults():
    v = verdict.coerce({"state": "WATCH", "confidence": 5})   # out of range
    assert v["confidence"] == 1.0
    assert v["recommend_escalate"] is False                    # WATCH ⇒ no escalate default


def test_anomaly_defaults_escalate():
    v = verdict.coerce({"state": "ANOMALY"})
    assert v["recommend_escalate"] is True


def test_invalid_state_and_json():
    assert verdict.coerce('{"state":"BROKEN"}') is None
    assert verdict.coerce("not json") is None
    assert verdict.coerce(None) is None


def test_normal_helper():
    n = verdict.normal()
    assert n["state"] == "NORMAL" and n["suspected_cause"] is None
    assert verdict.is_valid(n)
