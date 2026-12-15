# CareHub firmware

| Folder | What | Use it when |
|---|---|---|
| **`carehub_node/`** | **CareHub Room Node 2.1**: WiFi sensing (CSI, or RSSI fallback) + optional LD2450 radar + optional call button, LED, buzzer; setup hotspot; password-protected settings and web firmware update | **Use this for every room.** |
| `carehub_esp32_csi/` | v1 sensing-only sketch | legacy, kept for reference |
| `carehub_ld2450_bridge/` | v1 radar-only bridge (HTTP) | legacy, kept for reference |

## Parts per room (about ₹1,500 / $20)
* ESP32 dev board: ESP32-WROOM DevKit, ESP32-S3 DevKitC or ESP32-C3 (any of these; S3 recommended)
* optional **HLK-LD2450** 24 GHz radar: real positions of up to 3 people in the Live 3D view
* optional push button / pull-cord switch for the **call button**, LED, 3.3 V active buzzer
* 5 V USB power supply (not a laptop port: the node must run 24/7)

## Wiring
```
LD2450 5V  → ESP32 5V (VIN)          Call button: one leg → GPIO (e.g. 27), other leg → GND
LD2450 GND → GND                     LED:  GPIO (default 2, the on-board LED) → 330 Ω → LED → GND
LD2450 TX  → ESP32 GPIO16 (radar RX) Buzzer (active, 3.3 V): GPIO (e.g. 25) → buzzer + ; buzzer − → GND
LD2450 RX  → ESP32 GPIO17 (radar TX)
```
ESP32-C3 has fewer pins: use e.g. radar RX 20 / TX 21, button 4, buzzer 5 (set them on the setup page).

## Build & flash
**With Docker (nothing else to install):** `bash firmware/docker-flash.sh` (classic ESP32) · `… esp32s3` · `… esp32c3`.
Builds in a container (`docker compose --profile firmware run --rm firmware esp32`), writes
`firmware/dist/carehub-node-<target>-full.bin` (whole flash, address **0x0**) and `…-ota.bin` (for the node's
*Firmware update* page), then flashes the board on USB. Docker Desktop on macOS/Windows can't reach USB, so the
flash step uses esptool on the host (one-time install into `~/.carehub-esptool`); on Linux the container flashes.
`bash firmware/docker-flash.sh esp32 build` only builds.

**No tools at all:** in Chrome/Edge open <https://espressif.github.io/esptool-js/> → *Connect* (pick the board's
USB port) → add `carehub-node-esp32-full.bin` at **0x0** → *Program*. Hold BOOT if it doesn't connect.

**Easiest (Mac/Linux, board on USB):** `bash firmware/flash.sh` (classic ESP32) · `bash firmware/flash.sh esp32s3` ·
`bash firmware/flash.sh esp32c3`. Installs PlatformIO into `~/.carehub-pio`, builds, uploads, records 30 s of serial
output; logs in `firmware/build.log` and `firmware/serial.log`.

**Arduino IDE 2**: Boards Manager → *esp32 by Espressif Systems* (2.0.x or 3.x). Open `carehub_node/carehub_node.ino`,
select your board, **Tools → Partition Scheme → "Minimal SPIFFS (1.9MB APP with OTA)"**, Upload.

**PlatformIO** (downloads everything itself):
```bash
pip install platformio
cd firmware
pio run -e esp32 -t upload      # or esp32s3 / esp32c3
pio device monitor              # serial log at 115200
```
GitHub: copy `ci/github-workflow-firmware.yml` to `.github/workflows/firmware.yml` in your repository – it then compiles all three targets on every push and keeps the `.bin` files as artifacts.

## First start
1. The LED blinks fast → the node is in setup mode. Join WiFi **CareHub-Setup-XXXX** (password `carehub123`).
2. The setup page opens (or browse to `http://192.168.4.1`). Choose the care home WiFi, enter the **room number**,
   a node name (e.g. `room101-a`), the CareHub server IP (blank = broadcast on the same network), the node key
   (`CAREHUB_NODE_KEY` on the server, optional but recommended), tick the features you wired, set an **admin password**.
3. Save → the node restarts, joins the WiFi and appears in **CareHub → Admin → ESP32 devices**. CareHub creates the
   room from the node's room number (a simulated demo room with that number switches to the node by itself), then
   press *Calibrate empty room* (room empty, 60 s). If a radar is fitted, add an *mmWave radar* object in
   **Live 3D → Edit layout** where it hangs.

Later: `http://<node-ip>/` (or `http://room101-a.local/`) shows status; **Settings** and **Firmware update** ask for user
`admin` + your admin password. Hold **BOOT** for 2 s while powering on to reopen the setup hotspot.

## LED meaning
| LED | Meaning |
|---|---|
| fast blink | setup hotspot active |
| slow blink | connecting to WiFi |
| short flash every 3 s | running normally |
| rapid flicker | **call button pressed, waiting for staff** |
| steady on (1 min) + double beep | a nurse acknowledged the call in CareHub: help is coming |
| burst pattern | "Identify" pressed in Admin → Devices |

## Use with RuView – also on a normal (classic) ESP32
RuView's own firmware targets the ESP32-S3 (C6/C5 experimental). Room Node 2.1 can stand in for it on **any ESP32
with CSI – classic ESP32 (WROOM/WROVER DevKit), S2, S3, C3**: it sends RuView's **ADR-018** binary CSI frames
(magic `0xC5110001`, 20-byte header + raw I/Q, the same bytes RuView's firmware forwards) straight to the RuView
sensing server, at up to 50 frames/s.

1. Run the RuView sensing server so it accepts LAN nodes, e.g. Docker:
   `docker run -d -p 3000:3000 -p 5005:5005/udp -e RUVIEW_API_TOKEN=… -e CSI_SOURCE=esp32 -e RUVIEW_UDP_ALLOW=192.168.1.0/24 ruvnet/wifi-densepose:latest`
   (native binary: `--udp-bind 0.0.0.0 --udp-allow 192.168.1.0/24`; on Docker Desktop for Mac `RUVIEW_UDP_ALLOW` must be the bridge gateway).
2. On the node's setup page → *RuView sensing server*: **RuView IP** = that computer, port **5005**, a **node id**
   unique per RuView server (1, 2, 3 …). Leave the CareHub fields set too if you also want the call button / radar /
   CareHub's own sensing – both streams run side by side.
3. Check without RuView: stop it and run `python3 tools/ruview_frame_check.py` on that computer – it decodes the frames and
   reports frames/s, subcarriers, channel, RSSI. Aim for ≥ 20 frames/s.
4. In CareHub: Admin → Rooms → data source **RuView sensing server**, URL `http://<ruview-ip>:3000`, token in
   `RUVIEW_API_TOKEN`. CareHub then reads RuView's vitals for that room, while the same node still delivers the call button
   and radar to CareHub.

Notes: classic ESP32 has the same CSI layout as the S3 (LLTF / HT-LTF / STBC × 64 subcarriers), so RuView's parser takes
the frames as they are; RuView's vitals accuracy on classic ESP32 hasn't been validated – compare with the S3 if you can.
The status page (`http://<node-ip>/`) shows the RuView target and frames sent; "needs CSI" means the board/core has
no CSI (e.g. ESP32-C6 on this firmware).

## How it talks to CareHub
UDP JSON to port 5600 every 0.5 s: `{"v":2,"node","room","mode":"csi|rssi","btn":<presses>,"calling","r":[[x,y,speed]…],"stat":{…},"f":[[t,rssi,g0..g7]…]}`.
CareHub sends commands to UDP 5601: `{"cmd":"ack|clear|identify|reboot","key":"…"}` (only accepted from the configured
server IP and, if set, with the node key).

## Tested hardware / connecting a board later
**Status (2026-11-30):** built for all three targets, protocol verified with `tools/esp32_emulator.py`; **not yet run on
a real board.** CareHub works without one (simulated rooms) – add the node whenever it's ready.
The **classic ESP32** (DevKit / WROOM-32) is the default everywhere: `carehub-node-esp32-full.bin`,
`bash firmware/docker-flash.sh` with no argument. S3/C3 are optional.

Checklist when you connect it:
1. `ls /dev/cu.*` must show `cu.usbserial-*`, `cu.SLAB_USBtoUART`, `cu.wchusbserial*` or `cu.usbmodem*`. If nothing new
   appears, the cable is charge-only or the hub/adaptor drops data – use a data cable straight into the computer.
   (CP210x boards on macOS: approve the Silicon Labs driver under *System Settings → Privacy & Security*.)
2. Flash: `bash firmware/docker-flash.sh` – or Chrome + esptool-js with `carehub-node-esp32-full.bin` at 0x0.
3. Serial log at 115200 (`firmware/serial.log`): look for `[csi] enabled` (else it falls back to RSSI), the WiFi join and
   UDP sending.
4. Setup hotspot as in *First start*; server = the CareHub machine's LAN IP (Mac: `ipconfig getifaddr en0`), port 5600,
   room number, and the **node key** – the server ignores nodes without it. View it with `grep CAREHUB_NODE_KEY .env`.
5. Check: `docker compose logs carehub` shows the node registering (`Ignoring node …: missing/wrong CAREHUB_NODE_KEY` =
   key mismatch); Admin → ESP32 devices shows it at ~20 fps, mode `csi`. Calibrate with the room empty, then compare
   breathing with a manual 60 s count.
6. Record the board, chip, CSI/RSSI mode and results here.

## Checks without hardware
`sh firmware/test/check.sh` compiles every sketch with g++ against minimal API stand-ins (`test/mock/`) to catch C++
errors. `python3 firmware/test/ruview_frame_test.py` builds ADR-018 frames with the firmware's serializer and decodes
them with an independent parser. Neither replaces the real ESP32 build above.
