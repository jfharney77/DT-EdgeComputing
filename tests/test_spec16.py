"""Spec 16 acceptance: control-loop safety, actuation envelope, liveness, config
validation, review bug fixes, dataset hygiene, self-describing UI."""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from central.central_agent import CentralAgent
from common import config_check, diagnosis, messages, obs, topics
from edge import rules
from edge.edge_agent import EdgeAgent
from edge.run_edge import load_config
from twin.engine import TwinEngine
from twin.state import TwinState

REPO = Path(__file__).resolve().parent.parent


def _edge(clock, publish=lambda *a, **k: None):
    cfg = load_config("config/edge-01.yaml")
    cfg["triage_interval_s"] = 0
    return EdgeAgent(cfg, publish, clock=clock)


def _control(updates, ttl=300):
    # Built through the ControlPush contract (improvement spec 2026-09-11 #3) so the
    # fixture produces exactly what CentralAgent puts on the bus.
    return messages.ControlPush(**{"from": "central-01", "ts": "2026-09-11T00:00:00.000Z",
                                   "threshold_updates": updates,
                                   "ttl_s": ttl}).to_payload()


# ------------------------------------------------------------------ R1: loop stability
def test_threshold_push_is_bounded_and_reverts_after_ttl():
    clk = {"t": 0.0}
    eng = TwinEngine("factory", clock=lambda: clk["t"])
    edge = eng.edges[0]
    baseline = {s: r["alarm"] for s, r in edge.rules.items()}

    eng.inject(edge.machine, "bearing_wear", severity=0.95)
    pushes = set()
    escalations = [0]
    eng.bus.subscribe(f"{eng.root}/escalation",
                      lambda t, p: escalations.__setitem__(0, escalations[0] + 1))
    for _ in range(300):                       # ≥5 re-escalations (cooldown 30s)
        clk["t"] += 1.0
        eng.step_once()
        for s, v in edge.pushed.items():
            pushes.add((s, v))

    assert escalations[0] >= 5, "scenario did not re-escalate enough to test the loop"
    # No ratchet: every push converged to ONE bounded value per sensor, ≥ the floor.
    by_sensor = {}
    for s, v in pushes:
        by_sensor.setdefault(s, set()).add(v)
    assert by_sensor, "no thresholds were pushed"
    for s, vals in by_sensor.items():
        assert len(vals) == 1, f"{s} ratcheted through {sorted(vals)}"
        (v,) = vals
        assert v >= diagnosis.PUSH_FLOOR * baseline[s]

    # Revert: clear the fault, pass the TTL → effective thresholds == configured baseline.
    eng.clear(edge.machine)
    clk["t"] += 301.0
    for _ in range(3):
        clk["t"] += 1.0
        eng.step_once()
    assert edge.pushed == {}
    eff = edge._effective_rules(clk["t"])
    assert {s: r["alarm"] for s, r in eff.items()} == baseline


# ------------------------------------------------------------ R2: actuation envelope
def test_central_rejects_hallucinated_updates():
    sent = []
    cfg = {"device_id": "central-t", "root": "factory", "machine_relationships": {}}
    bad = {"threshold_updates": {
        "edge-01": {"vibration": 0, "not_a_sensor": 2.0, "motor_temp": "NaN"},
        "unknown-device": {"vibration": 3.0},
    }, "scope": "single_machine", "severity": "high", "root_cause": "x",
       "recommended_action": "", "confidence": 0.9, "correlated_devices": [],
       "explanation": ""}
    agent = CentralAgent(cfg, lambda t, p, qos=0, retain=False: sent.append((t, p)),
                         clock=lambda: 100.0, diagnose=lambda e, c, r: bad)
    before = obs.metrics.snapshot().get("central_updates_rejected_total", 0)
    esc = {"msg_id": "m1", "device_id": "edge-01", "machine": "cnc_mill", "ts": "t",
           "triage": {"state": "ANOMALY", "confidence": 0.7, "suspected_cause": "x"},
           "baseline_thresholds": {"vibration": {"alarm": 3.5, "direction": "high"},
                                   "motor_temp": {"alarm": 80, "direction": "high"}}}
    agent.on_escalation("t", esc)
    controls = [p for t, p in sent if "/control/" in t]
    assert all(not p.get("threshold_updates") for p in controls), \
        f"hallucinated update reached the bus: {controls}"
    assert obs.metrics.snapshot()["central_updates_rejected_total"] >= before + 4


def test_edge_refuses_out_of_envelope_push_and_honours_revert():
    clk = {"t": 0.0}
    edge = _edge(lambda: clk["t"])
    base = edge.rules["vibration"]["alarm"]

    edge.on_control("t", _control({"vibration": 0}))            # way below floor
    edge.on_control("t", _control({"vibration": base * 2}))     # loosening — also refused
    # A non-numeric threshold is now refused by the ControlPush contract itself, before
    # it ever reaches the envelope check (improvement #3).
    edge.on_control("t", {**_control({"vibration": 3.0}),
                          "threshold_updates": {"vibration": "3.0"}})
    assert edge.pushed == {}

    edge.on_control("t", _control({"vibration": round(base * 0.9, 2)}))
    assert edge.pushed == {"vibration": round(base * 0.9, 2)}

    edge.on_control("t", _control({"vibration": None}))         # explicit revert
    assert edge.pushed == {}


def test_pushed_threshold_expires_after_ttl():
    clk = {"t": 0.0}
    edge = _edge(lambda: clk["t"])
    base = edge.rules["vibration"]["alarm"]
    edge.on_control("t", _control({"vibration": round(base * 0.9, 2)}, ttl=50))
    assert edge._effective_rules(10.0)["vibration"]["alarm"] == round(base * 0.9, 2)
    assert edge._effective_rules(51.0)["vibration"]["alarm"] == base
    assert edge.pushed == {}


# ------------------------------------------------------------------ R3: liveness
def test_twinstate_marks_machine_stale_when_telemetry_stops():
    clk = {"t": 0.0}
    st = TwinState("factory", clock=lambda: clk["t"], stale_after_s=10.0)
    st.apply("factory/cnc_mill/telemetry",
             {"machine": "cnc_mill", "sensors": {"vibration": 1.0}})
    assert st.snapshot()["machines"]["cnc_mill"]["stale"] is False
    clk["t"] = 11.0
    assert st.snapshot()["machines"]["cnc_mill"]["stale"] is True


def test_offline_status_reflected():
    st = TwinState("factory", clock=lambda: 5.0)
    st.apply("factory/cnc_mill/telemetry",
             {"machine": "cnc_mill", "sensors": {"vibration": 1.0}})
    st.apply("factory/edge-01/status", topics.offline_payload("edge-01", "cnc_mill"))
    snap = st.snapshot()
    assert snap["machines"]["cnc_mill"]["edge_state"] == "OFFLINE"
    assert any(e["type"] == "offline" for e in snap["recent_events"])


# --------------------------------------------------------------- R5: config validation
def test_config_pair_mismatch_fails_fast():
    edge_cfg = config_check.check_edge(load_config("config/edge-01.yaml"))
    sim_cfg = config_check.check_sim(load_config("config/mill.yaml"))
    config_check.check_pair(edge_cfg, sim_cfg)      # shipped pair is valid

    broken = {**edge_cfg, "rules": {**edge_cfg["rules"],
                                    "ghost_sensor": {"direction": "high", "warn": 1, "alarm": 2}}}
    with pytest.raises(config_check.ConfigError, match="ghost_sensor"):
        config_check.check_pair(broken, sim_cfg)

    misordered = {**edge_cfg, "rules": {"vibration": {"direction": "high", "warn": 5, "alarm": 2}}}
    with pytest.raises(config_check.ConfigError, match="warn"):
        config_check.check_edge(misordered)


def test_all_shipped_pairs_validate():
    import yaml
    cases = yaml.safe_load(open("config/usecases.yaml"))
    for case in cases.values():
        for pair in case["devices"]:
            config_check.check_pair(load_config(pair["edge"]), load_config(pair["sim"]))


def test_compute_trends_survives_absent_sensor():
    window = [{"a": 1.0}] * 8
    assert rules.compute_trends(window, ["a", "missing"])["missing"] == "stable"


# --------------------------------------------------------------- R6: review bug fixes
def test_scorecard_scores_fault_at_virtual_t_zero():
    st = TwinState("factory", clock=lambda: 0.0)
    st.apply("factory/cnc_mill/telemetry",
             {"machine": "cnc_mill", "sensors": {"vibration": 9.0},
              "_ground_truth": {"active_fault": "bearing_wear", "severity": 0.9}})
    st.apply("factory/edge-01/status",
             {"machine": "cnc_mill", "state": "ANOMALY", "confidence": 0.8})
    sc = st.snapshot()["machines"]["cnc_mill"]["scorecard"]
    assert sc["time_to_detect_s"] == 0.0        # onset at t=0.0 must still score


def test_schema_ok_never_raises_and_handlers_drop_unknown_major():
    log = obs.get_logger("t")
    assert topics.schema_ok({"schema_version": "abc"}, log) is False
    assert topics.schema_ok({"schema_version": None}, log) is False

    clk = {"t": 0.0}
    edge = _edge(lambda: clk["t"])
    base = edge.rules["vibration"]["alarm"]
    edge.on_control("t", {**_control({}), "schema_version": 999,
                          "threshold_updates": {"vibration": round(base * 0.9, 2)}})
    assert edge.pushed == {}                    # unknown major ⇒ dropped, not applied


def test_central_seen_set_is_bounded():
    cfg = {"device_id": "c", "root": "factory", "correlation_window_s": 10}
    clk = {"t": 0.0}
    agent = CentralAgent(cfg, lambda *a, **k: None, clock=lambda: clk["t"])
    for i in range(100):
        clk["t"] += 5.0
        agent.on_escalation("t", {"msg_id": f"m{i}", "device_id": "e", "machine": "m",
                                  "triage": {"state": "ANOMALY", "confidence": 0.7}})
    assert len(agent._seen) < 20                # pruned past 2× the window, not 100


def test_peer_reaction_capped_per_episode():
    clk = {"t": 0.0}
    edge = _edge(lambda: clk["t"])
    edge.cfg["peer_max_s"] = 60
    msg = {"schema_version": topics.MESSAGE_SCHEMA_VERSION, "from": "edge-02", "note": "x"}
    for t in range(0, 200, 10):                 # a peer spamming alerts every 10s
        clk["t"] = float(t)
        edge.on_peer("t", msg)
    # the episode cap stops the extension: sensitization must have ended well before 200s
    assert clk["t"] >= edge._peer_until, "peer spam kept the device sensitized past the cap"


# ------------------------------------------------------------ R7: dataset hygiene
def test_holdout_severities_never_in_train_and_normals_balanced():
    from finetune import export_dataset as ex
    edge_cfg = load_config("config/edge-01.yaml")
    sim_cfg = load_config("config/mill.yaml")
    seeds = range(10)
    holdout = {0.9}
    by_split = {"train": [], "val": [], "test": []}
    for seed, e in ex.generate(edge_cfg, sim_cfg, seeds, [0.5, 0.9], 1, 0.25, 0.55,
                               holdout_severities=holdout, balance_normal=True):
        label = json.loads(e["messages"][-1]["content"])
        by_split[ex._split(seed, seeds)].append(label)
    train_states = [l["state"] for l in by_split["train"]]
    # 0.9 ⇒ ANOMALY for both mill faults; with it held out, train has no ANOMALY labels
    assert "ANOMALY" not in train_states
    assert "ANOMALY" in [l["state"] for l in by_split["test"] + by_split["val"]]
    # balance: NORMAL scenario repeated per severity ⇒ NORMAL ≥ any one fault class
    n_normal = train_states.count("NORMAL")
    assert n_normal >= len(train_states) - n_normal - len(train_states) // 2


def test_min_separation_drops_sub_noise_examples():
    from finetune import export_dataset as ex
    edge_cfg = load_config("config/edge-01.yaml")
    sim_cfg = load_config("config/mill.yaml")
    stats = {}
    # An absurdly high separation bar drops every fault window; NORMALs survive.
    out = list(ex.generate(edge_cfg, sim_cfg, range(2), [0.9], 1, 0.25, 0.55,
                           min_separation=1e9, stats=stats))
    states = {json.loads(e["messages"][-1]["content"])["state"] for _, e in out}
    assert states == {"NORMAL"}
    assert stats["dropped_inseparable"] > 0


# ------------------------------------------------------- R4: dashboard token integrity
@pytest.fixture
def dash_server(monkeypatch):
    """A live dashboard server with a token set (module reloaded under the env)."""
    import importlib

    monkeypatch.setenv("DASHBOARD_TOKEN", "s3cret")
    import twin.dashboard as dash
    dash = importlib.reload(dash)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), dash.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", "s3cret"
    srv.shutdown()
    monkeypatch.delenv("DASHBOARD_TOKEN")
    importlib.reload(dash)                       # restore token-less module state


def _req(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, method=method,
                                 data=json.dumps(body).encode() if body else None,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_dashboard_requires_token_and_never_leaks_it(dash_server):
    base, token = dash_server
    for path in ("/", "/api/state", "/metrics", "/api/devices"):
        code, body = _req(base + path)
        assert code == 401, f"{path} served without a token"
        assert token not in body
    code, body = _req(f"{base}/?token={token}")
    assert code == 200 and token not in body     # page served, credential not embedded
    code, _ = _req(base + "/api/state", headers={"X-Auth-Token": token})
    assert code == 200


def test_dashboard_rejects_yaml_injection_in_model(dash_server):
    base, token = dash_server
    cfg_path = REPO / "config" / "edge-01.yaml"
    before = cfg_path.read_text()
    evil = 'x"\ntriage_backend: "slm'
    code, _ = _req(base + "/api/device/edge-01/model", method="POST",
                   body={"model": evil},
                   headers={"X-Requested-With": "dashboard", "X-Auth-Token": token,
                            "Content-Type": "application/json"})
    assert code == 400
    assert cfg_path.read_text() == before        # config untouched


# ------------------------------------------------------------- R8: self-describing UI
def test_ui_is_self_describing():
    html = (REPO / "twin" / "static" / "index.html").read_text(encoding="utf-8")
    assert html.count('title="') >= 15, "controls/metrics are missing hover tooltips"
    assert "How this demo works" in html          # intro/legend panel
    assert "(spec" not in html                    # no spec jargon in user-facing text
    for fault in ("bearing_wear", "refrigerant_leak", "connector_overheat"):
        assert fault in html                      # fault buttons carry descriptions
