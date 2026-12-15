#!/bin/sh
set -e
# First start: seed the config volume with the example facility
if [ ! -f /app/config/facility.json ]; then
  echo "[carehub] no config found – copying example facility.json into the config volume"
  cp /app/defaults/facility.json /app/config/facility.json
fi
if [ -z "$CAREHUB_TOKEN" ]; then
  echo "[carehub] WARNING: CAREHUB_TOKEN is empty – dashboard is open to the whole network"
fi
ARGS="--config /app/config/facility.json"
[ "${CAREHUB_SIMULATE:-0}" = "1" ] && ARGS="$ARGS --simulate"
exec python3 /app/run.py $ARGS "$@"
