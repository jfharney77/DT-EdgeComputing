"""Broker-backed integration test (spec 11 R2). Opt-in: self-skips when no broker/paho.

Proves the *real* MQTT path (not the in-process bus): a CentralAgent subscribed over a live
broker consumes an escalation and publishes a diagnosis. Run a broker first, e.g.
`docker run -d -p 1883:1883 eclipse-mosquitto`, then `pytest -m integration`.
"""
import time

import pytest

pytestmark = pytest.mark.integration

HOST, PORT = "localhost", 1883


def _broker_or_skip():
    try:
        from common import mqtt_helpers
    except Exception as exc:                     # paho not installed
        pytest.skip(f"paho-mqtt unavailable: {exc}")
    try:
        client = mqtt_helpers.connect(HOST, PORT, client_id="pytest-probe")
    except Exception as exc:                     # no broker listening
        pytest.skip(f"no MQTT broker on {HOST}:{PORT}: {exc}")
    return mqtt_helpers, client


def test_escalation_yields_diagnosis_over_mqtt():
    mqtt_helpers, client = _broker_or_skip()
    from central.central_agent import CentralAgent

    cfg = {"device_id": "central-test", "root": "factory",
           "machine_relationships": {"shared_coolant_loop": ["cnc_mill", "hydraulic_pump"]}}

    def publish(topic, payload, qos=0, retain=False):
        mqtt_helpers.publish_json(client, topic, payload, qos=qos, retain=retain)

    agent = CentralAgent(cfg, publish)
    mqtt_helpers.subscribe_json(client, "factory/escalation", agent.on_escalation, qos=1)

    got = {}
    mqtt_helpers.subscribe_json(client, "factory/central/diagnosis",
                                lambda _t, p: got.update(p), qos=1)

    escalation = {"msg_id": "it-1", "device_id": "edge-01", "machine": "cnc_mill", "ts": "t",
                  "triage": {"state": "ANOMALY", "confidence": 0.7,
                             "suspected_cause": "bearing wear", "summary": "s"},
                  "implicated": {"sensor": "vibration", "value": 4.0, "alarm": 3.5,
                                 "direction": "high"}}
    mqtt_helpers.publish_json(client, "factory/escalation", escalation, qos=1)

    for _ in range(50):                          # up to ~5s for the round trip
        if got:
            break
        time.sleep(0.1)

    client.loop_stop(); client.disconnect()
    assert got.get("diagnosis", {}).get("scope") == "single_machine"
    assert got["trigger_device"] == "edge-01"


def test_last_will_flips_status_to_offline():
    """Spec 16 R3: a client that dies without a clean DISCONNECT must have its retained
    status flipped to OFFLINE by the broker (Last Will)."""
    mqtt_helpers, watcher = _broker_or_skip()
    from common import topics

    status_topic = "factory/edge-lwt-test/status"
    got = []
    mqtt_helpers.subscribe_json(watcher, status_topic, lambda _t, p: got.append(p), qos=1)

    victim = mqtt_helpers.connect(
        HOST, PORT, client_id="pytest-lwt-victim",
        will=(status_topic, topics.offline_payload("edge-lwt-test", "cnc_mill")))
    mqtt_helpers.publish_json(victim, status_topic,
                              {"device_id": "edge-lwt-test", "machine": "cnc_mill",
                               "state": "NORMAL"}, qos=1, retain=True)
    time.sleep(0.5)

    # Die uncleanly: kill the socket without sending DISCONNECT → the broker fires the will.
    victim.loop_stop()
    sock = victim.socket()
    if sock is not None:
        sock.close()

    for _ in range(50):                          # up to ~5s for the will to arrive
        if any(p.get("state") == "OFFLINE" for p in got):
            break
        time.sleep(0.1)
    watcher.loop_stop(); watcher.disconnect()
    assert any(p.get("state") == "OFFLINE" for p in got), f"no OFFLINE will seen: {got}"
