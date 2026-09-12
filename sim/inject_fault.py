"""CLI to inject/clear a fault on a running simulator via MQTT (spec 01 R4, spec 04).

Examples:
  python -m sim.inject_fault --machine cnc_mill --fault bearing_wear --severity 0.6
  python -m sim.inject_fault --machine hydraulic_pump --fault seal_leak --duration 90
  python -m sim.inject_fault --machine cnc_mill --clear
"""
from __future__ import annotations

import argparse
import sys

from common import messages, mqtt_helpers
from sim.faults import FAULTS


def main() -> int:
    ap = argparse.ArgumentParser(description="Inject/clear a simulated fault")
    ap.add_argument("--machine", required=True,
                    help="machine name, e.g. cnc_mill or hydraulic_pump")
    ap.add_argument("--fault", choices=sorted(FAULTS), help="fault to inject")
    ap.add_argument("--severity", type=float, default=0.5, help="0..1")
    ap.add_argument("--onset", choices=["ramp", "immediate"], default=None)
    ap.add_argument("--duration", type=float, default=120.0, help="ramp seconds")
    ap.add_argument("--clear", action="store_true", help="clear active fault")
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    args = ap.parse_args()

    if not args.clear and not args.fault:
        ap.error("provide --fault NAME or --clear")

    topic = f"factory/sim/control/{args.machine}"
    # Built through the SimControl contract (improvement spec 2026-09-11 #3).
    msg = (messages.SimControl(action="clear") if args.clear
           else messages.SimControl(action="inject", fault=args.fault,
                                    severity=args.severity, duration_s=args.duration,
                                    onset=args.onset))
    payload = msg.to_payload()

    client = mqtt_helpers.connect(args.host, args.port, client_id="fault-injector")
    mqtt_helpers.publish_json(client, topic, payload, qos=1)
    # give the network loop a moment to flush, then exit
    import time
    time.sleep(0.3)
    client.loop_stop()
    client.disconnect()
    print(f"sent to {topic}: {payload}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
