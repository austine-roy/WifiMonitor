#!/bin/sh
# Host-side syntax/type check of the ESP32 sketches against minimal API stand-ins (catches C++ errors without the ESP32
# toolchain). The real build is `pio run` (see ../README.md) or the GitHub Actions workflow.
cd "$(dirname "$0")"
rc=0
for ino in ../carehub_node/carehub_node.ino ../carehub_esp32_csi/carehub_esp32_csi.ino ../carehub_ld2450_bridge/carehub_ld2450_bridge.ino; do
  printf '%s ... ' "$ino"
  if g++ -std=gnu++17 -fsyntax-only -Wall -Wno-unused-variable -Wno-unused-function -I mock -include Arduino.h -x c++ "$ino" 2> /tmp/fwcheck.log; then echo OK; else echo FAIL; cat /tmp/fwcheck.log; rc=1; fi
done
exit $rc
