#!/bin/sh
# Runs inside the firmware container (/fw = the repo's firmware/ folder).
#   carehub-fw <esp32|esp32s3|esp32c3>      build + write dist/*.bin
#   FLASH_PORT=/dev/ttyUSB0 carehub-fw esp32  also flash (Linux hosts: docker run --device /dev/ttyUSB0)
set -e
ENV="${1:-esp32}"
case "$ENV" in
  esp32)   CHIP=esp32;   BL=0x1000 ;;
  esp32s3) CHIP=esp32s3; BL=0x0 ;;
  esp32c3) CHIP=esp32c3; BL=0x0 ;;
  *) echo "unknown target '$ENV' (use esp32, esp32s3 or esp32c3)"; exit 2 ;;
esac
echo "== Building CareHub Room Node for $ENV (first run downloads the ESP32 toolchain, ~5-10 min) ..."
pio run -e "$ENV"
B=".pio/build/$ENV"
BOOT=$(find "$PLATFORMIO_CORE_DIR/packages/framework-arduinoespressif32" -name boot_app0.bin | head -1)
[ -n "$BOOT" ] || { echo "!! boot_app0.bin not found in the Arduino core"; exit 1; }
mkdir -p dist
esptool.py --chip "$CHIP" merge_bin -o "dist/carehub-node-$ENV-full.bin" \
  "$BL" "$B/bootloader.bin" 0x8000 "$B/partitions.bin" 0xe000 "$BOOT" 0x10000 "$B/firmware.bin"
cp "$B/firmware.bin" "dist/carehub-node-$ENV-ota.bin"
echo "== Built:"
ls -l dist/carehub-node-"$ENV"-*.bin
if [ -n "$FLASH_PORT" ]; then
  echo "== Flashing $FLASH_PORT (hold BOOT if it stays at 'Connecting...')"
  esptool.py --chip "$CHIP" --port "$FLASH_PORT" -b 460800 write_flash 0x0 "dist/carehub-node-$ENV-full.bin"
fi
