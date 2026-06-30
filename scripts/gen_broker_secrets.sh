#!/usr/bin/env bash
# Generate broker secrets for the hardened stack (phase 7): a self-signed CA + server cert
# (server-side TLS) and a Mosquitto password file. Outputs to docker/certs/ and docker/passwd
# — both gitignored, never commit them.
#
#   scripts/gen_broker_secrets.sh [username] [password]
#
# Certs use openssl (required). The password file uses the eclipse-mosquitto image's
# mosquitto_passwd (needs Docker running); if Docker is unavailable the script prints the
# one command to run later.
set -euo pipefail
cd "$(dirname "$0")/.."

USER="${1:-twin}"
PASS="${2:-twinpass}"
CERTS=docker/certs
mkdir -p "$CERTS"

echo "==> generating self-signed CA + server cert in $CERTS"
openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
  -keyout "$CERTS/ca.key" -out "$CERTS/ca.crt" -subj "/CN=dt-edge-ca" 2>/dev/null
openssl req -newkey rsa:2048 -nodes \
  -keyout "$CERTS/server.key" -out "$CERTS/server.csr" -subj "/CN=mosquitto" 2>/dev/null
openssl x509 -req -in "$CERTS/server.csr" -CA "$CERTS/ca.crt" -CAkey "$CERTS/ca.key" \
  -CAcreateserial -days 825 -out "$CERTS/server.crt" \
  -extfile <(printf "subjectAltName=DNS:mosquitto,DNS:localhost") 2>/dev/null
rm -f "$CERTS/server.csr" "$CERTS/ca.srl"
chmod 640 "$CERTS"/*.key
echo "    CA: $CERTS/ca.crt   server: $CERTS/server.crt"

echo "==> generating password file docker/passwd for user '$USER'"
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  docker run --rm -v "$PWD/docker:/work" eclipse-mosquitto:2 \
    mosquitto_passwd -b -c /work/passwd "$USER" "$PASS"
  echo "    wrote docker/passwd"
else
  echo "    Docker not available — create it later with:"
  echo "    docker run --rm -v \"\$PWD/docker:/work\" eclipse-mosquitto:2 \\"
  echo "      mosquitto_passwd -b -c /work/passwd $USER $PASS"
fi

cat <<EOF

Done. Bring up the hardened stack with:
  MQTT_USERNAME=$USER MQTT_PASSWORD=$PASS \\
  docker compose -f docker-compose.yml -f docker-compose.secure.yml up --build
EOF
