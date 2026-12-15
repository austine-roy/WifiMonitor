#!/bin/bash
# Build the Room Node firmware in Docker, then flash the ESP32 on USB.
#   bash firmware/docker-flash.sh              # classic ESP32 (DevKit / WROOM) – default
#   bash firmware/docker-flash.sh esp32s3      # or esp32c3
#   bash firmware/docker-flash.sh esp32 build  # build only (no board needed)
# The build runs in Docker (no PlatformIO on your computer). Docker Desktop on macOS/Windows cannot reach USB
# devices, so flashing uses esptool on the host (installed once into ~/.carehub-esptool, ~10 MB).
# On Linux the container flashes directly. Logs: firmware/build.log, firmware/serial.log.
cd "$(dirname "$0")/.." || exit 1
ENV="${1:-esp32}"; MODE="${2:-flash}"
case "$ENV" in esp32|esp32s3|esp32c3) ;; *) echo "target must be esp32, esp32s3 or esp32c3"; exit 2 ;; esac
CHIP="$ENV"; BIN="firmware/dist/carehub-node-$ENV-full.bin"
: > firmware/build.log
log() { echo "$@" | tee -a firmware/build.log; }

docker info >/dev/null 2>&1 || { log "!! Docker is not running – start Docker Desktop (or the docker service) and retry"; exit 1; }

find_port() {
  ls /dev/cu.usbserial* /dev/cu.SLAB_USBtoUART* /dev/cu.wchusbserial* /dev/cu.usbmodem* /dev/ttyUSB* /dev/ttyACM* 2>/dev/null | head -1
}
PORT="${PORT:-$(find_port)}"

if [ "$(uname)" = "Linux" ] && [ "$MODE" = "flash" ] && [ -n "$PORT" ]; then
  log "== Building + flashing in Docker via $PORT"
  docker compose --profile firmware run --rm --device "$PORT" -e FLASH_PORT="$PORT" firmware "$ENV" 2>&1 | tee -a firmware/build.log
  exit "${PIPESTATUS[0]}"
fi

log "== Building firmware for $ENV in Docker ..."
docker compose --profile firmware run --rm firmware "$ENV" 2>&1 | tee -a firmware/build.log
[ "${PIPESTATUS[0]}" = "0" ] && [ -f "$BIN" ] || { log "!! BUILD FAILED – see firmware/build.log"; exit 1; }
[ "$MODE" = "build" ] && { log "== Done: $BIN (flash at 0x0) and ${BIN%-full.bin}-ota.bin (web update)"; exit 0; }

if [ -z "$PORT" ]; then
  log "!! No ESP32 found on USB. Plug it in with a DATA cable (charge-only cables don't work). Boards with a CP210x or"
  log "   CH340 chip may need the driver: https://www.silabs.com/developers/usb-to-uart-bridge-vcp-drivers or WCH CH34x."
  log "   Or flash from Chrome without installing anything: https://espressif.github.io/esptool-js/ → Connect →"
  log "   add $BIN at address 0x0 → Program."
  exit 1
fi

VENV="$HOME/.carehub-esptool"
if [ ! -x "$VENV/bin/esptool.py" ]; then
  log "== Installing esptool into $VENV (one time) ..."
  python3 -m venv "$VENV" >> firmware/build.log 2>&1 && "$VENV/bin/pip" install -q "esptool>=4.7,<5" >> firmware/build.log 2>&1 \
    || { log "!! could not install esptool – use the Chrome flasher above instead"; exit 1; }
fi
log "== Flashing $PORT (if it stays at 'Connecting...', hold the BOOT button for 2 s)"
"$VENV/bin/esptool.py" --chip "$CHIP" --port "$PORT" -b 460800 write_flash 0x0 "$BIN" 2>&1 | tee -a firmware/build.log
[ "${PIPESTATUS[0]}" = "0" ] || { log "!! FLASH FAILED – try again holding BOOT, or a lower speed: edit -b 460800 to 115200"; exit 1; }

log "== Flashed. Recording 30 s of serial output → firmware/serial.log"
"$VENV/bin/python" - "$PORT" <<'PY' 2>&1 | tee firmware/serial.log
import sys, time, serial
s = serial.Serial(sys.argv[1], 115200, timeout=0.5)
s.dtr = False; s.rts = True; time.sleep(0.1); s.rts = False
end = time.time() + 30
while time.time() < end:
    line = s.readline().decode("utf-8", "replace").rstrip()
    if line:
        print(line, flush=True)
PY
log "== Done. With your phone join WiFi 'CareHub-Setup-XXXX' (password carehub123) and enter your WiFi, this"
log "   computer's LAN IP as the CareHub server ($(ipconfig getifaddr en0 2>/dev/null || hostname -I 2>/dev/null | cut -d' ' -f1)), port 5600 and the room number."
