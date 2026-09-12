"""Run one edge agent against a live MQTT broker (spec 02).

Example:
  python -m edge.run_edge --config config/edge-01.yaml
  python -m edge.run_edge --scenario factory --device edge-01

Needs a broker + a running simulator publishing telemetry. For a broker-free
demonstration of the triage/escalation logic, use `python -m edge.selftest` instead.
"""
from __future__ import annotations

import argparse
import signal
import sys

import yaml

from common import config_check, mqtt_helpers, scenarios, topics
from edge import slm
from edge.edge_agent import EdgeAgent


def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _resolve_config(ap, args) -> str:
    """``--scenario NAME --device KEY`` resolves the edge config (improvement spec #4);
    ``--config PATH`` still works and wins if both are given."""
    if args.config:
        return args.config
    if not args.scenario:
        ap.error("provide --config PATH, or --scenario NAME --device KEY")
    try:
        sc = scenarios.load(args.scenario)
    except ValueError as exc:
        ap.error(str(exc))
    if not args.device:
        ap.error("--scenario needs --device (device_id or machine), one of: "
                 + ", ".join(d["device_id"] for d in sc["devices"]))
    try:
        return scenarios.device(sc, args.device)["edge"]
    except ValueError as exc:
        ap.error(str(exc))


def main() -> int:
    ap = argparse.ArgumentParser(description="Edge device agent")
    ap.add_argument("--config", help="path to edge yaml")
    ap.add_argument("--scenario", help="scenario name from config/scenarios/ "
                                       "(with --device, resolves --config for you)")
    ap.add_argument("--device", help="device_id or machine within --scenario")
    ap.add_argument("--backend", choices=["rules", "slm"], default=None,
                    help="override triage_backend in the config")
    ap.add_argument("--cv-export", action="store_true",
                    help="export this device's SLM context to twin/cv_states (spec 10)")
    args = ap.parse_args()
    config = _resolve_config(ap, args)

    cfg = config_check.check_edge(load_config(config))   # fail fast on typos (spec 16 R5)
    status_topic = topics.status_for(cfg["root"], cfg["device_id"])
    offline = topics.offline_payload(cfg["device_id"], cfg["machine"])
    client = mqtt_helpers.connect(
        cfg["mqtt"]["host"], cfg["mqtt"]["port"], client_id=f"edge-{cfg['device_id']}",
        will=(status_topic, offline), retry_s=120,            # LWT + startup backoff (R3)
    )

    def publish(topic, payload, qos=0, retain=False):
        mqtt_helpers.publish_json(client, topic, payload, qos=qos, retain=retain)

    # Pick the triage backend: rules (default) or an Ollama SLM behind the same schema.
    classify = slm.build_classifier(cfg, backend=args.backend, cv_export=args.cv_export)
    backend = args.backend or cfg.get("triage_backend", "rules")
    print(f"[edge {cfg['device_id']}] triage backend: {backend}"
          + (f" (model {cfg.get('model')})" if backend == "slm" else ""), file=sys.stderr)

    agent = EdgeAgent(cfg, publish, classify=classify)
    mqtt_helpers.subscribe_json(client, agent.topics["telemetry"], agent.on_telemetry, qos=0)
    mqtt_helpers.subscribe_json(client, agent.topics["control"], agent.on_control, qos=1)
    mqtt_helpers.subscribe_json(client, agent.topics["peer"], agent.on_peer, qos=1)

    print(f"[edge {cfg['device_id']}] listening on {agent.topics['telemetry']} "
          f"(root={cfg['root']})", file=sys.stderr)

    stop = {"go": True}
    signal.signal(signal.SIGINT, lambda *_: stop.update(go=False))
    while stop["go"]:
        signal.pause()

    # Clean shutdown publishes the same OFFLINE the LWT would (spec 16 R3).
    mqtt_helpers.publish_json(client, status_topic, offline, qos=1, retain=True)
    client.loop_stop()
    client.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
