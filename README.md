# CareHub – contact-free resident monitoring for care homes

CareHub watches every resident room of an old age home using **WiFi sensing**: no cameras, no wearables.
It tracks **heart rate, breathing, sleep, movement and falls** per room. It alerts the nurse station
immediately and **escalates** to the head nurse, the duty doctor and the administrator if nobody responds.

> ⚠️ **Not a certified medical device.** WiFi-derived vitals are estimates (RuView itself labels its vitals
> "unvalidated"). Use CareHub as an *additional* safety net next to normal rounds and nurse-call systems,
> and validate it against clinical equipment before relying on it.

```
 Room 101   Room 102   Room 103 …           CareHub server (Mac / Linux / Docker)          Staff
┌────────┐ ┌────────┐ ┌────────┐            ┌──────────────────────────────────┐   ┌──────────────────┐
│ESP32 or│ │ESP32 or│ │RuView  │  UDP/REST  │ sources → rules engine → alerts  │──▶│ Nurse dashboard  │
│RuView  │ │RuView  │ │server  │ ─────────▶ │ sleep analysis · escalation      │──▶│ Telegram/SMS/call│
└────────┘ └────────┘ └────────┘  MQTT/HTTP │ SQLite history · admin · analytics│──▶│ Email / webhook  │
                                            └──────────────────────────────────┘   └──────────────────┘
```

## Features

| Area | What you get |
|---|---|
| **Live monitor** | Room grid per floor, heart rate, breathing and movement per resident, asleep/awake/out-of-room status, flashing cards and full-width emergency banner, alarm sound, acknowledge/resolve with notes, per-resident 6 h charts, sleep history |
| **Alerts** | Fall (sensor event) · suspected fall (sudden movement → stillness) · no movement after a fall · high/low heart rate · rapid/slow breathing · **apnea** (breathing stopped) · distress · daytime inactivity · **out of room at night** (wandering) · **poor sleep** (nightly) · sensor offline · two people in room |
| **Escalation** | Per-severity ladders, e.g. critical: floor nurse + head nurse now → doctor after 2 min (voice call) → administrator after 5 min. Stops as soon as someone acknowledges. |
| **Admin panel** | Rooms & residents (conditions, care notes, family contact), **personal thresholds per resident**, data source per room, ESP32 device list + room assignment + empty-room calibration, staff contacts + test buttons, escalation editor, facility night hours, floors → nurse station, system health, audit log, raw JSON with automatic backups. No restart needed. |
| **Analytics** | Plain-language "needs attention" list, alerts per day/type/room, staff response times, vitals summary per resident, hourly trends, sleep score trends, CSV export (vitals, alerts, sleep) |
| **Room Node firmware** *(v1.4/1.5)* | One ESP32 firmware per room – classic ESP32, S2, S3, C3 – **also feeds RuView (ADR-018) from a normal ESP32**; WiFi sensing + optional mmWave radar + **call button** with LED/buzzer feedback ("help is coming"), phone setup, password-protected settings, web firmware updates, Identify/Reboot from Admin |
| **Live 3D room view** *(v1.2)* | RuView-style live scene of every room: furniture and other objects, WiFi sensor/router with animated signal paths, people as 17-point skeletons (standing, walking, sitting, lying, fallen) breathing at the measured rate, sensing-field glow, emergency beacons; wall-display grid + rotatable focus view; drag-and-drop room layout editor |
| **Staff accounts** *(v1.1)* | Personal sign-in with name + PIN, roles nurse / senior / admin, account lockout, shared nurse-station screens where staff confirm with name + PIN, real names on every acknowledgement and in the audit log |
| **Shift handover** *(v1.1)* | Printable per-floor report (last 8/12/24 h): residents needing attention first, every alert with who responded and how fast, vitals ranges, last night's sleep, **shift notes**, signature lines. Daily summary by email/Telegram. |
| **Resident report** *(v1.6)* | Printable 7/14/30-day report per resident for families and doctors: plain-language summary of what changed vs the previous period (sleep, breathing pauses, restlessness, heart rate, activity, falls), daily charts, nightly sleep details (fell asleep, woke, time to sleep, longest sleep), alerts and staff notes |
| **Mobile app** *(v1.1)* | Install on Android/iPhone from the browser ("Add to Home screen"), pop-up notifications with vibration for critical alerts, phone layout, and a loud **"connection lost – not receiving alerts"** warning if the device drops off the network |
| **Reliability** *(v1.1)* | Repeat reminders until someone acknowledges a critical alert, `/health` endpoint, dead-man's-switch heartbeat to an outside uptime monitor, automatic database upgrades |
| **Data sources** | RuView REST · **plain ESP32 on your normal WiFi** (own firmware) · RuView MQTT · HTTP push from any device · simulator |
| **Deploy** | Pure Python standard library (3.9+): no installs. Or `docker compose up -d`. |

## Quick start with a live ESP32

The default configuration listens for a CareHub Room Node in room 107 on UDP port 5600.
The node and server must use the same node key. See [firmware setup](firmware/README.md).
For this setup, motion detection has been tested. Heart and breathing rates remain
experimental. A dash indicates an unavailable estimate.

```bash
cd WifiMonitor
python3 run.py
```

Open [CareHub](http://localhost:8800). For a separate demo, use a fresh checkout
and run `python3 run.py --config tests/demo-facility.json --simulate` there.
Keep test readings separate from the live database.

## First-time setup: staff accounts

On a fresh install CareHub is in **setup mode** (open to anyone on the network) until the first account exists:
1. Open **Admin → Staff accounts → + Add staff member**, create yourself as `admin` with a PIN
   (or from a terminal: `python3 run.py --create-admin yourname`).
2. You are sent to the sign-in page. From then on everyone needs their own account.
3. Add each nurse (`nurse`), shift leads (`senior`) and managers (`admin`).
4. Nurse-station wall screen: open `/login` → *Use an access token* with `CAREHUB_TOKEN`. It shows everything,
   and staff confirm their name + PIN when they acknowledge an alert.

## Family portal
Room panel → **Family** → *Invite a family member* (senior/admin): enter the name, tick that the resident (or their
representative) agrees, **Create invitation link**, and send the link privately to that person's phone. It works
once, for 7 days, and signs that phone in for 90 days; *Remove access* signs it out immediately. Families see last
night's sleep, a 7-night chart, today's activity compared with usual, and can message the care team (staff see 💬 on
the room card). They never see alerts, live location or vital-sign numbers – tell them about incidents yourself.
**From home** the server must be reachable from the internet: use `docker/Caddyfile.family-public` with a real domain
so that *only* the family page is public – never expose the staff dashboard.

## Getting up at night (falls prevention)
Most falls happen when a frail resident gets out of bed alone at night. For residents at high falls risk:
Admin → Rooms → Edit → **High falls risk → alert when getting up at night**. When they wake and start getting up,
staff see *"Getting up at night – may need help"* for a few minutes – go and help before a fall happens.

## Repositioning (pressure-sore prevention)
For residents who must be turned regularly: Admin → Rooms → Edit → **Needs turning every…** (2–6 hours). The room
card counts down ("🔄 Turn due in 25 min"); if the resident hasn't clearly moved by then, a *Repositioning due* alert
appears. After turning them, scan the door label and tap **🔄 Repositioned** (or close the alert) – the clock starts
again and the handover shows who did it and when. If the resident turns by themselves, the sensors notice and the
clock restarts on its own.

## Resident photos
Admin → Rooms → Edit → **📷 Take or choose photo** adds a small picture of the resident, shown on the room card,
the room panel and the room-check page, so new or agency staff know who they are looking after. Ask the resident
(or family) first. Only signed-in staff can see it – families never do – and when the resident moves out it is
archived with their records and removed.

## Incident reports
After closing a fall (or breathing / call) alert, CareHub asks **"Write the incident report now?"** – or use
*+ New incident report* in the room panel. The form is already filled with what the sensors recorded (time, response,
where the resident was, heart rate and breathing before and after); staff tick what they saw and did, possible causes
and what changes now, then **Submit**. A senior reviews it (Live monitor → room → Incident reports). Analytics shows
fall patterns: time of day, place, and residents who fell more than once.

## Slow changes over weeks
Day-to-day alerts can't see gradual decline. The resident report has a **Long-term trends** section (3, 6 or 12
months, week by week) and Analytics lists **📉 Slow changes**: residents whose last 4 weeks differ from their own
previous 2 months – less active, sleeping less, resting heart rate creeping up, spending more time in the room.
Use it as a prompt for a care review or a GP visit, not as a diagnosis. It needs about 8 weeks of data.

## When a resident leaves or a new one arrives
Admin → Rooms & residents → **🚪 Move out** on the room, choose the reason, confirm. CareHub saves an archive of that
resident's records (download it for the care file; later again under System health), closes their alerts, ends their
family's portal access and marks the room empty (no alerts while empty). When the next person arrives use
**🏠 Move in**: their reports, charts, family page and exports start that day – nothing from the previous resident
appears. (Editing the name in *Edit* is only for correcting a typo, not for a new person.)

## Room checks (night rounds)
Admin → Rooms & residents → **🖨 Door labels** → print and stick one label per door (open that page from the
address staff phones use, e.g. `https://<server>.local`, so the codes point there). On a round, staff scan the
label with the phone camera and tap **✓ Resident OK**, **⚠ Needs attention** (with a note) or **🚪 Not in room**.
The live monitor shows when each room was last checked and turns a room **⏰ due** when the interval passes
(Admin → Home, floors & night hours: default every 120 min at night). The handover report lists all checks.

## Shifts – who is on duty
Each nurse taps **⚪ Start shift** at the top (phone or desk), picks their floor, and **End my shift** when leaving
(forgotten shifts end after 14 h). Alerts then reach the people working: the floor's staff first, everyone on duty if
nobody answers, and off-duty phones only if it's still unanswered after the second escalation step. Put **`@duty`**
in an escalation step (Admin → Escalation) with SMS or voice to call the on-duty staff's own phones (enter phone
numbers in Admin → Staff). Who worked appears on the handover report.

## Languages
Tap **🌐** in the header (or on the sign-in / family page) to switch between English, हिन्दी, മലയാളം and தமிழ் on that
device – each nurse's phone can use its own language. The translations still need a check by native speakers before
go-live: `docs/translations-review.md` lists every string side by side; corrections go into `web/i18n.js`.

## New here?
Open **❓ Help** at the top of any page. Admins see a **🚀 Getting started** checklist on the live monitor until the
setup is complete, and every new device gets a short guided tour (*Show me around* replays it).

## Dark design (default)
CareHub uses a dark, low-glare design by default. The 🌓 button switches to *Day* or *Auto* (dark only during the
night hours set in Admin → Facility); each screen remembers its choice. Printouts are always light. Animations are
switched off automatically on devices set to "reduce motion".

## Phones and tablets (mobile app)
Open `http://<server-ip>:8800` on the phone (same WiFi), sign in, then *Add to Home screen* (Android Chrome:
menu ⋮ → Install app · iPhone Safari: Share → Add to Home Screen). Tap **📱 Enable alert notifications**.
Critical alerts then pop up with vibration while the app is open or in the background. Notes:
* Browsers only allow notifications from **HTTPS** sites or `localhost`. Use the built-in HTTPS option:
  in `.env` set `CAREHUB_IP` (the server's LAN IP), `CAREHUB_HOST` (its Bonjour name, e.g. `Office-Mac.local` – keeps
  working when the IP changes), `CAREHUB_TRUST_PROXY=1` and `CAREHUB_BIND=127.0.0.1`, run
  `docker compose --profile https up -d`, then on each phone open `http://<server-ip>/ca.crt` once and trust it:
  * **iPhone/iPad**: Safari → Allow download → Settings → *Profile Downloaded* → Install → then
    Settings → General → About → Certificate Trust Settings → turn on *Caddy Local Authority*.
  * **Android**: Settings → Security → Encryption & credentials → Install a certificate → *CA certificate* → the file.
  * **Mac** (server itself): `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ca.crt`.
  Use `https://<host>.local` (or `https://<server-ip>`) from then on.
* **Alerts with the app closed (Web Push, v1.6)**: over HTTPS the dashboard shows **📱 Get alerts on this device** –
  tap it once per phone (a test notification arrives). Critical alerts then arrive like a messaging app's, also when
  CareHub is closed. iPhone: add CareHub to the Home Screen first and tap the button inside that app (iOS 16.4+).
  Staff with a floor in their account get their floor's alerts; everyone gets an alert once it escalates.
  Pushes travel encrypted through Google/Apple/Mozilla's push service, so the server needs internet access for this;
  Telegram/SMS/voice escalation still backs it up.
* If the phone or screen loses its connection for ~45 s it shows a red banner and vibrates: *not receiving alerts*.

## Live 3D room view
Open **Live 3D**. *All rooms* is made for the nurse-station wall screen; click a room for the focus view (drag to rotate,
scroll to zoom, *Top view*, *Auto-rotate*, toggles for WiFi paths / sensing field / labels).

**What the people in the scene mean.** A single WiFi link measures breathing, heart rate and movement, but it can't
pinpoint *where* someone is. So by default CareHub **infers** position and posture from state:
asleep → lying in bed · moving → walking around the room · resting → sitting in the chair · fall alert → on the floor
(where they were walking, otherwise beside the bed) · second person → standing near the door. These show the tag
**"est."**. Real positions are used when a device provides them:
* mmWave radar (e.g. HLK-LD2450) or any tracker → `POST /api/ingest/{room}` with
  `"persons":[{"x":1.2,"y":2.0,"posture":"standing"}]` (metres from the back-left corner of the room plan)
* **mmWave radar (recommended for real positions)**: an HLK-LD2450 (~$15, tracks 3 people) on an ESP32 running
  `firmware/carehub_ld2450_bridge`. Add an **mmWave radar** object in *Edit layout* where it hangs (rotate it to face into
  the room), set up the bridge from your phone (hotspot *CareHub-Radar-XXXX*), done. It works together with any vitals
  source. Test without hardware: `python3 tools/radar_emulator.py --room 101 --visitor`.
* RuView pose → set `"ruview_pose": true` on the room; raw keypoints appear in a side panel. RuView itself calls its
  live single-node pose model first-cut, so treat it as indicative.

**Room layouts.** Admins press **✎ Edit layout** in the focus view: drag objects, add (bed, wardrobe, bathroom, chair,
sofa, table, door, window, TV, wheelchair, commode, WiFi sensor, router/AP), rotate (R), resize, set room size, then
*Save this room* or *Save to ALL rooms*. Put the sensor and router where they really are; ideally the bed lies between them.

**24 h activity.** The room panel shows where the resident spent the last 24 h (in bed, chair, moving about,
bathroom, on the floor, out of the room) and *24 h heatmap* shades the floor plan. With radar this is measured; without
it, it reflects the inferred posture (still useful: e.g. "in bed 22 h"). The handover report includes it and flags
residents who stayed in bed for more than 90 % of the shift.

## Shift handover & daily summary
**Handover** tab → choose floor and period → **Print / PDF**. Add *notes for the next shift* from the report or a
room panel. Set the daily summary time, recipients and channels in **Admin → Facility & floors**
(*Send daily summary now* to test).

**Resident report (v1.6)**: room panel → **📄 Weekly report** (or *7-day report* on the handover page) →
choose 7, 14 or 30 days → **Print / PDF**. It compares the period with the one before and lists concerns in plain
language, e.g. "Sleeping 2.0 h less per night", "About 8 breathing pauses per hour asleep – consider a sleep-apnoea
assessment". Meant for family meetings and GP visits; it is indicative, not a diagnosis.

## Watchdog (when CareHub itself fails)
CareHub can't page anyone if its own server is off. Create a free check at healthchecks.io (or an Uptime Kuma
"push" monitor), put its URL in `HEARTBEAT_URL`, and set that service to SMS the administrator when pings stop.
`GET /health` (no login, no resident data) returns 200 when the monitoring loop is running, 503 when it stalls;
the Docker healthcheck uses it.

## Quick start with Docker Engine

```bash
cp .env.example .env               # notification secrets, optional kiosk token, HEARTBEAT_URL
docker compose up -d --build       # http://<server-ip>:8800
docker compose --profile mqtt up -d              # + Mosquitto for RuView MQTT
docker compose --profile ruview up -d            # + example RuView sensing servers
docker compose logs -f carehub
docker compose exec carehub python3 run.py --config /app/config/facility.json --create-admin yourname
```
Config and data live in the `carehub-config` / `carehub-data` volumes, so admin edits survive upgrades.
Linux: `docker compose -f docker-compose.yml -f docker-compose.host.yml up -d` (host networking) lets
ESP32 sensors with a blank server IP be discovered by broadcast. On Docker Desktop (macOS/Windows), enter
the server's LAN IP on each sensor instead. Back up with
`docker run --rm -v carehub_carehub-data:/d -v $PWD:/b alpine tar czf /b/carehub-data.tgz -C /d .`

## Connecting sensors – choose per room (Admin → Rooms → Data source)

### A. CareHub Room Node (ESP32) on your existing WiFi (`esp32`) – cheapest, no RuView needed
**One firmware for every room: `firmware/carehub_node`** (full guide: [`firmware/README.md`](firmware/README.md)).
It does WiFi sensing, plus optionally an **LD2450 radar** (real positions) and a **call button** (bedside / bathroom
pull-cord → critical alert at once; the node's LED goes steady and it beeps when a nurse acknowledges).
1. Flash it: `bash firmware/docker-flash.sh` (builds in Docker, flashes over USB), or flash the ready
   `firmware/dist/carehub-node-esp32-full.bin` at 0x0 from Chrome (<https://espressif.github.io/esptool-js/>), or
   Arduino IDE (board *ESP32 Dev Module* / S3 / C3, Partition Scheme *Minimal SPIFFS … with OTA*) or
   `cd firmware && pio run -e esp32 -t upload`. Later updates: upload the `.bin` on the node's own web page.
   **The room is created automatically** from the room number you enter on the sensor (Admin → Rooms →
   ⚡ Generate rooms creates a whole range in advance, e.g. 101–120). Two or more sensors in one room are combined.
2. Power it in the room. It opens the hotspot **CareHub-Setup-XXXX** (password `carehub123`). Join it with a
   phone, pick the care home's WiFi, enter the password, the **room number** and (optionally) the CareHub
   server IP. A blank IP means broadcast on the LAN.
3. It appears in **Admin → ESP32 devices** within seconds. It is auto-matched to its room, or you can assign
   it there and press **Calibrate empty room** (60 s, room empty).
4. Mount 1–1.5 m high with the bed between the sensor and the WiFi access point if possible. One sensor per room.
   Expected rate: 15–25 frames/s (shown in Devices).

What you get: presence, movement, falls, breathing rate and apnea. Heart rate is **experimental** on plain
ESP32 and is only shown when its confidence passes `min_confidence`. ESP32-C6 and other boards fall back
to **RSSI-only** (presence and movement). Multi-AP buildings are fine: the sensor follows roaming. Reset the
settings by holding BOOT at power-on, or via the sensor's own web page (`http://<sensor-ip>/`).

### B. RuView sensing server (`ruview`) – best accuracy (now also with a classic ESP32)
RuView's firmware needs an ESP32-S3, but the **CareHub Room Node firmware can feed RuView from a normal ESP32** too:
set *RuView IP / port 5005 / node id* on the node's setup page and it sends RuView's ADR-018 CSI frames
(see [`firmware/README.md` → Use with RuView](firmware/README.md)). Verify with `python3 tools/ruview_frame_check.py`.
Run one RuView sensing server per room (or per room cluster) with its ESP32-S3 nodes as in the
[RuView docs](https://github.com/ruvnet/RuView). Set the room's URL (e.g. `http://192.168.10.101:3000`) and
put the token in `RUVIEW_API_TOKEN`. CareHub polls `/api/v1/vital-signs`, `/api/v1/status` and
`/api/v1/edge-vitals` (fall, presence, distress, sleeping). RuView only reports heart and breathing rate when
**one person** is in the room and calibration passes, so single-occupancy rooms work best.

### C. RuView via MQTT (`mqtt`)
Run RuView with `--mqtt` against the Mosquitto container. Add to `facility.json`:
`"mqtt": {"host": "mosquitto", "topic_template": "ruview/{device}/{slug}"}` and per room `"mqtt": {"device": "…"}`.
RuView's docs don't list exact state-topic names, so check them with `mosquitto_sub -v -t '#'` and adjust
`topic_template` or set `room.mqtt.topics`. Needs `pip install paho-mqtt` (already in the Docker image).

### D. HTTP push (`push`) – any device or integration
```bash
curl -X POST http://carehub:8800/api/ingest/101 -H "Authorization: Bearer $CAREHUB_INGEST_TOKEN" \
  -d '{"heart_bpm":72,"breathing_bpm":14,"present":true,"motion":5,"fall":false,"heart_conf":0.9}'
```
Send at least every 30 s (data older than 60 s = sensor offline). `fall: true` raises a fall alert once.

## Notifications (environment variables – never in the config file)

| Channel | Variables | Contact field |
|---|---|---|
| Telegram | `TELEGRAM_BOT_TOKEN` (create with @BotFather; add the bot to the nurses' group) | `telegram_chat_id` |
| SMS + voice call | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM` | `phone` (+91…) |
| Email | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | `email` |
| Webhook | `ALERT_WEBHOOK_URL` (JSON POST: PagerDuty, n8n, a nurse-call gateway…) | – |

Use **Admin → Staff contacts → test buttons** to verify each channel. Every notification attempt is logged per alert.

## Security
* Set `CAREHUB_NODE_KEY` and the same key on every Room Node: other devices on the WiFi can then neither inject
  readings nor fake call-button presses, and nodes only accept commands from your server.
* **First start**: until the first account exists, admin access needs the one-time **setup code** printed in the
  server log (`docker compose logs carehub`, or `docker compose exec carehub cat /app/data/setup-code.txt`). Enter it on
  the sign-in page, then create your admin under Admin → Staff. (A browser on the server itself, without Docker, needs
  no code.) The code stops working once the first account exists.
* `.env`: keep every comment on its own line – Docker Compose treats `KEY=   # text` as the value `# text`.
  CareHub ignores secrets starting with `#`, but recreate `.env` if it came from a template older than v1.6.
* Docker runs CareHub read-only, as non-root, with no Linux capabilities and memory/process limits
  (`docker-compose.yml`). With the HTTPS profile set `CAREHUB_BIND=127.0.0.1` and `CAREHUB_TRUST_PROXY=1`.
  PINs are stored salted and hashed (PBKDF2-SHA256, 200k rounds); sessions last 12 h in an HttpOnly cookie.
* `CAREHUB_TOKEN` (nurse-station kiosk) and `CAREHUB_ADMIN_TOKEN` (automation) are optional shared tokens; keep them secret.
* Keep CareHub on the facility LAN/VPN. For remote access, put it behind a reverse proxy with HTTPS (Caddy, nginx).
* Health data is personal data: restrict who has the tokens, keep `retention_days` as short as policy allows, and protect backups.

## FHIR export for doctors
Resident report → **⬇ FHIR for doctor** (senior/admin) downloads a standard FHIR R4 file (hourly heart and breathing
rate, nightly sleep, listed conditions) that GP and hospital systems can import. Send it only through a secure
channel. To load it straight into a FHIR server:
```bash
curl -o r101.json -H "Authorization: Bearer <token>" "https://<server>/api/rooms/101/fhir?days=30&type=transaction"
curl -X POST -H "Content-Type: application/fhir+json" --data-binary @r101.json https://<fhir-server>/fhir
```

## Nurse-call, PA, corridor lights & Home Assistant
**Admin → 🔌 Nurse-call & PA** → pick a preset, adapt the URL, **Test**, **Save**:
* **💡 Corridor light (relay)** – a dome light or buzzer on a Shelly / Tasmota WiFi relay comes **on** while an alert
  for that floor is unanswered and goes **off** when a nurse acknowledges (or when resolved – your choice).
* **📢 PA / text-to-speech** – sends e.g. "Emergency in room 104, Fall detected. Staff to room 104." to a TTS/PA box.
* **🏠 Home Assistant** – webhook trigger with all alert fields: drive speakers, lights, TVs, phones.
* **📟 Nurse-call / pager gateway** – JSON for every alert event, signed with `CAREHUB_HOOK_SECRET`.

Other systems can raise calls in CareHub (they escalate like the bedside button):
```bash
curl -X POST https://<server>/api/call -H "Authorization: Bearer $CAREHUB_INGEST_TOKEN" \
     -H "Content-Type: application/json" -d '{"room":"104","message":"Bathroom pull-cord","source":"nurse-call"}'
# reset at the bedside:  -d '{"room":"104","cancel":true}'
```

## Backups
CareHub backs itself up every night at 03:30 (and at start-up if there's no recent backup) and keeps the last 14:
database, configuration, sensor calibration. With Docker they land in the **`backups/`** folder next to
`docker-compose.yml` on the host. **Admin → Health → Backups** shows the last one, has *Back up now* and downloads.
Change time / count with `server.backup_time` / `server.backup_keep` in `facility.json`. Backups contain health data –
keep a copy off the server (an encrypted USB disk or encrypted cloud folder), and protect it like the live system.

**Off-site copy (strongly recommended)** – encrypted on this computer, then sent to your Nextcloud / NAS (WebDAV)
and/or a USB disk. In `.env` set `CAREHUB_BACKUP_PASSPHRASE` (12+ characters – **write it down and keep it in the
office safe**; without it the copies can't be restored) and, for WebDAV, `CAREHUB_OFFSITE_USER` /
`CAREHUB_OFFSITE_PASSWORD` (Nextcloud: an app password). In `facility.json` → `server`:
```json
"offsite": {"webdav_url": "https://cloud.example.org/remote.php/dav/files/carehub/backups/", "keep": 30}
```
(or `"dir": "/app/offsite"` with that folder mounted into the container). Admin → Health → **Send latest off-site now**
tests it. To restore an off-site copy use the same command below with the `.tar.gz.enc` file; it asks for the passphrase.

Restore (Docker):
```bash
docker compose stop carehub
docker compose run --rm -it carehub --restore /app/backups/carehub-YYYYMMDD-HHMMSS.tar.gz
docker compose up -d
```
Without Docker: stop CareHub, `python3 run.py --restore backups/<file>`, start it again. The files that were replaced
are kept as `*.before-restore-<time>`. On Linux hosts give the container's user the folder once: `sudo chown 1000 backups`.

## Project layout
```
run.py                     start server (--simulate, --create-admin)  carehub/app.py  core loop, alerts, schedulers, health
carehub/auth.py            accounts, PINs, sessions carehub/report.py  handover, resident report, digest
carehub/scene.py           room layouts, posture/position estimates   web/live.html + web/scene3d.js  live 3D view (canvas engine, no libraries)
carehub/config.py          facility.json loader    carehub/rules.py    alert rules + sleep analysis
carehub/sources.py         RuView REST/MQTT, sim   carehub/esp32.py    plain-ESP32 CSI → vitals DSP + UDP listener
carehub/notify.py          channels + escalation   carehub/store.py    SQLite
carehub/server.py          HTTP API, SSE, admin    web/                monitor, handover, analytics, admin, login, PWA (no frameworks)
firmware/carehub_node      Room Node 2.0 firmware (use this)   firmware/README.md  parts, wiring, flashing
firmware/platformio.ini    build esp32 / s3 / c3               firmware/test/check.sh  host syntax check
firmware/carehub_esp32_csi, carehub_ld2450_bridge   legacy v1 single-purpose sketches
tools/esp32_emulator.py    fake Room Nodes (--button-at)        tools/radar_emulator.py  fake radar
tools/ruview_frame_check.py  decode a node's RuView frames        firmware/flash.sh  one-command build + flash
firmware/docker-flash.sh   build in Docker + flash              firmware/dist/  ready .bin files (full @0x0, ota)
ci/github-workflow-firmware.yml  CI: compile firmware + run server tests (copy to .github/workflows/)
config/facility.json       rooms, thresholds, contacts, escalation
tests/                     python3 -m unittest discover -s tests
Dockerfile, docker-compose*.yml, docker/   container deployment
AGENT.md                   engineering handoff: design, status, next steps
```

## API (all JSON; session cookie from `POST /api/login {username,pin}`, or `Authorization: Bearer <token>`)
`GET /health` (public) · `GET /api/auth` · `POST /api/login` · `POST /api/logout` · `GET /api/me` · `POST /api/me/pin {old,new}` ·
`GET /api/report?floor=&hours=12` · `GET /api/rooms/{id}/summary?days=7` · `POST /api/admin/rooms/generate` · `GET /api/push` · `GET /api/duty` · `/api/rooms/{id}/family[/invite|/messages|/{member}]` · `/api/family/{claim,summary,messages,logout}` · `POST /api/duty/start|end` · `POST /api/call` · `GET /api/rooms/{id}/fhir` · `POST /api/admin/integrations/test` · `POST /api/push/subscribe|unsubscribe|test` · `GET|POST /api/rooms/{id}/notes` · `GET /api/admin/users` · `PUT|DELETE /api/admin/users/{username}` ·
`POST /api/admin/digest` · `GET /api/live` · `POST /api/rooms/{id}/radar {targets}` · `GET /api/rooms/{id}/activity?hours=24` · `PUT|DELETE /api/admin/rooms/{id}/layout` · `POST /api/admin/layout/apply-all {layout}` · `POST /api/admin/devices/{node}/cmd {identify|reboot}` ·
`GET /api/summary` · `GET /api/rooms` · `GET /api/rooms/{id}` · `GET /api/rooms/{id}/history?hours=6` ·
`GET /api/rooms/{id}/sleep` · `GET /api/alerts[?status=all&hours=24]` · `POST /api/alerts/{id}/ack|resolve {by,note}` ·
`GET /api/events` (Server-Sent Events: room, alert, notify, config) · `GET /api/analytics?hours=168` ·
`GET /api/export/{readings|alerts|sleep}.csv` · `POST /api/ingest/{room}` · `POST /api/sleep/run` ·
Admin: `GET|PUT /api/admin/config` · `POST /api/admin/rooms` · `DELETE /api/admin/rooms/{id}` ·
`PUT|DELETE /api/admin/contacts/{key}` · `PUT /api/admin/section/{facility|defaults|escalation|floors|server|mqtt}` ·
`GET /api/admin/devices` · `POST /api/admin/devices/assign` · `POST /api/admin/rooms/{id}/calibrate` ·
`GET /api/admin/health|channels|audit` · `POST /api/admin/test-notify`
