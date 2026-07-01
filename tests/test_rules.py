"""Rule classifier + trends (spec 11 / spec 02)."""
from edge import rules

RULES = {"vibration": {"direction": "high", "warn": 2.5, "alarm": 3.5}}
CAUSES = {"vibration": "bearing wear"}


def _trends(vals):
    window = [{"vibration": v} for v in vals]
    return rules.compute_trends(window, RULES.keys())


def test_normal_below_warn():
    v = rules.classify({"vibration": 1.0}, _trends([1.0] * 6), RULES, CAUSES)
    assert v["state"] == "NORMAL" and v["recommend_escalate"] is False


def test_watch_between_warn_and_alarm():
    v = rules.classify({"vibration": 2.8}, _trends([2.8] * 6), RULES, CAUSES)
    assert v["state"] == "WATCH"


def test_anomaly_past_alarm_names_cause_and_escalates():
    v = rules.classify({"vibration": 4.0}, _trends([1, 2, 3, 4, 4, 4]), RULES, CAUSES)
    assert v["state"] == "ANOMALY"
    assert v["recommend_escalate"] is True
    assert v["suspected_cause"] == "bearing wear"


def test_low_direction_sensor():
    r = {"pressure": {"direction": "low", "warn": 8.0, "alarm": 6.5}}
    assert rules.classify({"pressure": 6.0}, {}, r, {})["state"] == "ANOMALY"
    assert rules.classify({"pressure": 9.0}, {}, r, {})["state"] == "NORMAL"


def test_trend_rising():
    assert _trends([1, 1, 2, 3, 4, 5])["vibration"] == "rising"
