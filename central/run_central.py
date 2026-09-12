"""Run the central node against a live MQTT broker (spec 03).

Example:
  python -m central.run_central --config config/central-01.yaml

Needs a broker + edge agents publishing escalations. For a broker-free demonstration of
the diagnosis/correlation/control loop, use `python -m central.selftest` instead.
"""
from __future__ import annotations

import argparse
import signal
import sys

from central import llm
from central.central_agent import CentralAgent
from common import mqtt_helpers, scenarios, topics
from edge.run_edge import load_config


def main() -> int:
    ap = argparse.ArgumentParser(description="Central node agent")
    ap.add_argument("--config", help="path to central yaml")
    ap.add_argument("--scenario", help="scenario name from config/scenarios/ — resolves "
                                       "--config from the scenario's `central:` key")
    ap.add_argument("--backend", choices=["rules", "llm"], default=None,
                    help="override diagnosis_backend in the config")
    args = ap.parse_args()
    if not args.config:
        if not args.scenario:
            ap.error("provide --config PATH or --scenario NAME")
        try:
            args.config = scenarios.load(args.scenario)["central"]
        except ValueError as exc:
            ap.error(str(exc))

    cfg = load_config(args.config)
    backend = args.backend or cfg.get("diagnosis_backend", "rules")
    diagnose = llm.make_llm_diagnoser(cfg) if backend == "llm" else None

    status_topic = topics.status_for(cfg["root"], cfg["device_id"])
    offline = topics.offline_payload(cfg["device_id"])
    client = mqtt_helpers.connect(
        cfg["mqtt"]["host"], cfg["mqtt"]["port"], client_id=f"central-{cfg['device_id']}",
        will=(status_topic, offline), retry_s=120,           # LWT + startup backoff (spec 16 R3)
    )

    def publish(topic, payload, qos=0, retain=False):
        mqtt_helpers.publish_json(client, topic, payload, qos=qos, retain=retain)

    agent = CentralAgent(cfg, publish, diagnose=diagnose)
    root = cfg["root"]
    mqtt_helpers.subscribe_json(client, f"{root}/escalation", agent.on_escalation, qos=1)
    mqtt_helpers.subscribe_json(client, topics.telemetry_wildcard(root), agent.on_telemetry, qos=0)

    print(f"[central {cfg['device_id']}] listening on {root}/escalation "
          f"(backend={backend}" + (f", model {cfg.get('model')}" if backend == "llm" else "") + ")",
          file=sys.stderr)

    stop = {"go": True}
    signal.signal(signal.SIGINT, lambda *_: stop.update(go=False))
    while stop["go"]:
        signal.pause()

    mqtt_helpers.publish_json(client, status_topic, offline, qos=1, retain=True)
    client.loop_stop()
    client.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
