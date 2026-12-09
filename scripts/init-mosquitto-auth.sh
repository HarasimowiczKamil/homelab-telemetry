#!/usr/bin/env bash
set -euo pipefail

PASSWD_FILE="${1:-mosquitto/config/passwd}"
INGESTOR_USER="${MQTT_INGESTOR_USER:-ingestor}"
INGESTOR_PW="${MQTT_INGESTOR_PASSWORD:-test_mqtt_ingestor}"
TS3_USER="${MQTT_TS3_USER:-ts3_collector}"
TS3_PW="${MQTT_TS3_PASSWORD:-test_mqtt_ts3}"

mkdir -p "$(dirname "${PASSWD_FILE}")"
: > "${PASSWD_FILE}"

docker run --rm -v "$(pwd)/$(dirname "${PASSWD_FILE}"):/work" eclipse-mosquitto:2.0.20 sh -c "
  mosquitto_passwd -b -c /work/$(basename "${PASSWD_FILE}") '${INGESTOR_USER}' '${INGESTOR_PW}'
  mosquitto_passwd -b /work/$(basename "${PASSWD_FILE}") '${TS3_USER}' '${TS3_PW}'
  chmod 0700 /work/$(basename "${PASSWD_FILE}")
"
echo "Generated ${PASSWD_FILE}"
