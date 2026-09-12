"""Run one machine simulator (spec 01).

Publishes telemetry to MQTT at the configured rate and listens on the machine's
sim-control topic for fault inject/clear commands.

Examples:
  # Print telemetry to stdout, no broker needed (great first smoke test):
  python -m sim.run_simulator --config config/mill.yaml --dry-run --ticks 5

  # Publish to a real broker at the configured rate:
  python -m sim.run_simulator --config config/mill.yaml
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
import time

import yaml

from common import bus, messages, scenarios
from sim.machine_simulator import MachineSimulator


def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _handle_control(sim: MachineSimulator, payload: dict) -> None:
    """Process a sim-control message, validated against the SimControl contract."""
    msg = bus.consume(payload, messages.SimControl, topic="sim/control")
    if msg is None:
        return
    try:
        if msg.action == "inject":
            if not msg.fault:
                raise ValueError("inject needs a fault name")
            sim.inject(name=msg.fault, severity=msg.severity, onset=msg.onset,
                       duration_s=msg.duration_s)
            print(f"[control] injected {msg.fault} sev={msg.severity}", file=sys.stderr)
        elif msg.action == "clear":
            sim.clear()
            print("[control] cleared fault", file=sys.stderr)
        else:
            print(f"[control] ignoring unknown action: {msg.action}", file=sys.stderr)
    except (KeyError, ValueError) as exc:
        print(f"[control] bad command {payload!r}: {exc}", file=sys.stderr)


def _resolve_config(ap, args) -> str:
    """``--scenario NAME --device KEY`` resolves the config (improvement spec #4);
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
                 + ", ".join(d["machine"] for d in sc["devices"]))
    try:
        return scenarios.device(sc, args.device)["sim"]
    except ValueError as exc:
        ap.error(str(exc))


def main() -> int:
    ap = argparse.ArgumentParser(description="Physical-process simulator")
    ap.add_argument("--config", help="path to machine yaml")
    ap.add_argument("--scenario", help="scenario name from config/scenarios/ "
                                       "(with --device, resolves --config for you)")
    ap.add_argument("--device", help="machine or device_id within --scenario")
    ap.add_argument("--dry-run", action="store_true",
                    help="print telemetry to stdout instead of publishing to MQTT")
    ap.add_argument("--ticks", type=int, default=0,
                    help="stop after N samples (0 = run forever)")
    ap.add_argument("--rate", type=float, default=None,
                    help="override publish rate in Hz")
    args = ap.parse_args()
    config = _resolve_config(ap, args)

    from common import config_check
    cfg = config_check.check_sim(load_config(config))    # fail fast on typos (spec 16 R5)
    rate = args.rate or cfg.get("publish_rate_hz", 1.0)
    period = 1.0 / rate
    sim = MachineSimulator(cfg)

    client = None
    status_topic = offline = None
    if not args.dry_run:
        from common import mqtt_helpers, topics
        root = cfg["publish_topic"].split("/", 1)[0]
        status_topic = topics.status_for(root, cfg["device_id"])
        offline = topics.offline_payload(cfg["device_id"], cfg["machine"])
        client = mqtt_helpers.connect(
            cfg["mqtt"]["host"], cfg["mqtt"]["port"],
            client_id=f"sim-{cfg['machine']}",
            will=(status_topic, offline), retry_s=120,        # LWT + backoff (spec 16 R3)
        )
        mqtt_helpers.subscribe_json(
            client, cfg["control_topic"],
            lambda _topic, payload: _handle_control(sim, payload),
            qos=1,
        )
        print(f"[sim] {cfg['machine']} publishing to "
              f"{cfg['publish_topic']} at {rate} Hz", file=sys.stderr)

    running = {"go": True}
    signal.signal(signal.SIGINT, lambda *_: running.update(go=False))

    count = 0
    while running["go"]:
        sample = sim.step()
        if args.dry_run:
            print(json.dumps(sample))
        else:
            from common import mqtt_helpers
            mqtt_helpers.publish_json(client, cfg["publish_topic"], sample, qos=0)
        count += 1
        if args.ticks and count >= args.ticks:
            break
        time.sleep(period)

    if client is not None:
        from common import mqtt_helpers
        mqtt_helpers.publish_json(client, status_topic, offline, qos=1, retain=True)
        client.loop_stop()
        client.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
