#!/usr/bin/env bash
# Docker Compose smoke test (improvement spec 2026-09-11 #5).
#
# Brings the factory stack up, waits for the twin dashboard's health endpoint, injects one
# canned fault through the dashboard's MQTT-mode API, and asserts that the escalation
# reached central/ and produced a diagnosis. Then tears everything down.
#
# No model is ever pulled: triage and diagnosis run on the deterministic rule backends,
# which is the stubbed-SLM path (edge/rules.py is the same fallback the SLM tier uses).
#
#   scripts/smoke_compose.sh                 # default: docker-compose.yml (factory)
#   COMPOSE_FILE=docker-compose.home.yml scripts/smoke_compose.sh
set -euo pipefail

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.yml}"
MACHINE="${MACHINE:-cnc_mill}"
FAULT="${FAULT:-bearing_wear}"
PORT="${PORT:-8077}"
BOOT_TIMEOUT="${BOOT_TIMEOUT:-90}"
SETTLE_TIMEOUT="${SETTLE_TIMEOUT:-60}"
BASE="http://localhost:${PORT}"
# Binding 0.0.0.0 inside the container means the dashboard requires a token (spec 16 R4);
# compose ships a well-known one for the demo/CI stack.
export DASHBOARD_TOKEN="${DASHBOARD_TOKEN:-dt-edge-demo}"
AUTH=(-H "X-Auth-Token: ${DASHBOARD_TOKEN}")

cd "$(dirname "$0")/.."
compose() { docker compose -f "$COMPOSE_FILE" "$@"; }

cleanup() {
  local rc=$?
  if [ $rc -ne 0 ]; then
    echo "--- smoke FAILED (rc=$rc); recent logs ---" >&2
    compose logs --tail=60 || true
  fi
  compose down -v --remove-orphans || true
  exit $rc
}
trap cleanup EXIT

echo "== bringing up $COMPOSE_FILE =="
compose up -d --build

echo "== waiting for the dashboard health endpoint (${BOOT_TIMEOUT}s) =="
for i in $(seq 1 "$BOOT_TIMEOUT"); do
  if curl -fsS "${BASE}/healthz" >/dev/null 2>&1; then
    echo "healthy after ${i}s: $(curl -fsS "${BASE}/healthz")"
    break
  fi
  [ "$i" -eq "$BOOT_TIMEOUT" ] && { echo "dashboard never became healthy" >&2; exit 1; }
  sleep 1
done

echo "== waiting for telemetry to reach the twin =="
for i in $(seq 1 30); do
  if curl -fsS "${AUTH[@]}" "${BASE}/api/state" | grep -q '"latest_sensors": *{ *"'; then break; fi
  [ "$i" -eq 30 ] && { echo "no telemetry reached the twin state mirror" >&2; exit 1; }
  sleep 1
done

echo "== injecting ${FAULT} on ${MACHINE} =="
curl -fsS -X POST "${BASE}/api/fault" "${AUTH[@]}" \
  -H 'Content-Type: application/json' \
  -H 'X-Requested-With: dashboard' \
  -d "{\"machine\": \"${MACHINE}\", \"fault\": \"${FAULT}\", \"severity\": 0.9}"
echo

echo "== waiting for an escalation to reach central (${SETTLE_TIMEOUT}s) =="
for i in $(seq 1 "$SETTLE_TIMEOUT"); do
  if compose logs central-01 2>/dev/null | grep -q "escalation from"; then
    echo "central saw an escalation after ${i}s"
    break
  fi
  [ "$i" -eq "$SETTLE_TIMEOUT" ] && { echo "no escalation reached central/" >&2; exit 1; }
  sleep 1
done

echo "== asserting the twin recorded a diagnosis =="
state=$(curl -fsS "${AUTH[@]}" "${BASE}/api/state")
echo "$state" | python3 -c '
import json, sys
body = json.load(sys.stdin)
s = body.get("state", body)          # compose mode wraps it: {"running":true,"state":{...}}
diag = (s.get("central") or {}).get("last_diagnosis")
assert diag, "twin has no central diagnosis"
assert s["metrics"]["escalations"] > 0, "twin counted no escalations"
print("diagnosis:", diag.get("root_cause"), "| scope:", diag.get("scope"),
      "| escalations:", s["metrics"]["escalations"])
'

echo "== smoke PASSED =="
