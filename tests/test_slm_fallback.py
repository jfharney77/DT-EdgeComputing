"""SLM classifier robustness (spec 11 / spec 02): validate + retry + rule fallback.

The rule engine must never disappear — an unreachable model or invalid JSON falls back to it.
"""
from common import ollama
from edge import rules, slm

CFG = {"machine": "cnc_mill", "root": "factory", "model": "llama3.2"}
RULES = {"vibration": {"direction": "high", "warn": 2.5, "alarm": 3.5}}
CAUSES = {"vibration": "bearing wear"}
ANOMALOUS = {"vibration": 4.0}


def test_fallback_when_model_unreachable(monkeypatch):
    def boom(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(ollama, "chat", boom)

    classify = slm.make_slm_classifier(CFG)
    got = classify(ANOMALOUS, {}, RULES, CAUSES)
    expected = rules.classify(ANOMALOUS, {}, RULES, CAUSES)
    assert got == expected                       # exactly the rule verdict
    assert got["state"] == "ANOMALY"


def test_fallback_when_model_returns_garbage(monkeypatch):
    monkeypatch.setattr(ollama, "chat", lambda *a, **k: "not json at all")
    classify = slm.make_slm_classifier(CFG)
    assert classify(ANOMALOUS, {}, RULES, CAUSES)["state"] == "ANOMALY"


def test_uses_valid_model_output(monkeypatch):
    monkeypatch.setattr(ollama, "chat", lambda *a, **k:
                        '{"state":"WATCH","confidence":0.42,"summary":"m",'
                        '"suspected_cause":null,"recommend_escalate":false}')
    classify = slm.make_slm_classifier(CFG)
    v = classify(ANOMALOUS, {}, RULES, CAUSES)   # model overrides rules when valid
    assert v["state"] == "WATCH" and v["confidence"] == 0.42


def test_retries_once_then_succeeds(monkeypatch):
    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return "garbage"
        return '{"state":"ANOMALY","confidence":0.9,"summary":"m","suspected_cause":"x","recommend_escalate":true}'
    monkeypatch.setattr(ollama, "chat", flaky)
    classify = slm.make_slm_classifier(CFG)
    v = classify(ANOMALOUS, {}, RULES, CAUSES)
    assert calls["n"] == 2 and v["confidence"] == 0.9
