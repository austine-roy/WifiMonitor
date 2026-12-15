#!/bin/bash
# One command to build + flash the CareHub Room Node firmware from a Mac/Linux computer with the ESP32 on USB.
#   bash flash.sh            # classic ESP32 (ESP32-WROOM / DevKit)    – default
#   bash flash.sh esp32s3    # ESP32-S3        bash flash.sh esp32c3   # ESP32-C3
# Installs PlatformIO into ~/.carehub-pio (first run downloads ~1 GB of ESP32 tools), builds, uploads, then records
# 30 s of the board's serial output. Everything is logged to firmware/build.log and firmware/serial.log.
cd "$(dirname "$0")" || exit 1
ENV="${1:-esp32}"
VENV="$HOME/.carehub-pio"
PIO="$VENV/bin/pio"
: > build.log; : > serial.log
log() { echo "$@" | tee -a build.log; }

log "== CareHub firmware flash – $(date) – target: $ENV"
if [ ! -x "$PIO" ]; then
  log "== Installing PlatformIO into $VENV (one time) ..."
  python3 -m venv "$VENV" >> build.log 2>&1 || { log "!! python3 -m venv failed – install Python 3 from python.org"; exit 1; }
  "$VENV/bin/pip" install -q --upgrade pip platformio >> build.log 2>&1 || { log "!! pip install platformio failed (see build.log)"; exit 1; }
fi
log "== USB serial devices:"
"$PIO" device list 2>&1 | grep -E "^/dev/|Description" | tee -a build.log
log "== Building + uploading (if it stops at 'Connecting....', hold the BOOT button on the board for 2 s) ..."
"$PIO" run -e "$ENV" -t upload 2>&1 | tee -a build.log
rc=${PIPESTATUS[0]}
if [ "$rc" != "0" ]; then log "!! BUILD/UPLOAD FAILED (exit $rc) – the full log is firmware/build.log"; exit "$rc"; fi
log "== Upload OK. Recording 30 s of serial output → firmware/serial.log"
"$VENV/bin/python" - <<'PY' 2>&1 | tee -a serial.log
import time, serial, serial.tools.list_ports as lp
ports = [p.device for p in lp.comports() if any(k in (p.device + " " + str(p.description)).lower()
         for k in ("usbserial", "slab", "wch", "cp210", "ch34", "usbmodem", "uart", "ttyusb", "ttyacm"))]
if not ports:
    print("no ESP32 serial port found"); raise SystemExit
print("reading", ports[0])
s = serial.Serial(ports[0], 115200, timeout=0.5)
s.dtr = False; s.rts = True; time.sleep(0.1); s.rts = False        # reset the board so we see the boot log
end = time.time() + 30
while time.time() < end:
    line = s.readline().decode("utf-8", "replace").rstrip()
    if line:
        print(line, flush=True)
PY
log "== Done. Next: join the WiFi 'CareHub-Setup-XXXX' (password carehub123) with your phone to set the node up."
