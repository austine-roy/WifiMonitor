# Changelog

## 1.6.0 – 2026-11-30
- **Resident photos** so new and agency staff recognise who they are caring for: Admin → Rooms → Edit →
  *📷 Take or choose photo* (phone camera works). The picture is cropped and shrunk to a small JPEG on the device
  before upload, then shown on the room card, the room panel, the room-check page (*"Make sure this is the right
  person."*) and the incident report. Staff only (senior/admin can change it, any staff can see it), never shown to
  families or the public, stored next to the database (owner-only, not in the web folder), tied to the current stay
  so a new resident never inherits it; on move-out it goes into the resident archive and is deleted. Uploads and
  removals are in *Who did what*. Ask the resident (or family) first.
- **New dark design, now the default** (🌓 still switches to day or auto): deep blue-black base with soft light
  gradients, lifted cards with hairline borders, one electric-blue accent, status colours as glows on tinted
  backgrounds (emerald fine, amber look, rose-red go, violet asleep), a solid deep-red emergency banner, frosted-glass
  header on wide screens. Printouts stay light.
- **Fluid animations**: panels and room cards rise in one after another, status colours glide when a room changes,
  heart/breathing numbers flash softly only when they really move (≥ 3 bpm / ≥ 2 per min – no constant shimmer),
  emergency cards pulse with a red glow (kept through live updates), the room panel glides in over a dimmed
  backdrop, alerts slide in, toasts rise and fade, buttons press, the theme switch fades. All motion is switched off
  on devices set to reduce motion.
- Fixed on the way: with the blurred header the phone's bottom tab bar jumped into the header (backdrop-filter
  creates a containing block for fixed elements) – blur is now wide-screen only; the phone header's button row
  scrolls instead of running off the screen.
- **Falls prevention – "Getting up at night"**: per resident *High falls risk → alert when getting up at night*
  (Admin → Rooms → Edit, `thresholds.bed_exit_alert`). When such a resident has slept ≥ 10 min at night and then
  moves a lot (≥ 30 %), a warning *"Getting up at night – may need help"* opens for 3 minutes, so staff can be there
  before a fall; it clears itself when they settle back or leave the room (which has its own alert). Close reasons:
  "Helped to the toilet – back in bed", "Settled back to sleep", "Was fine – no help needed", "Fell – incident report"
  (offers the incident report). Quiet for other residents, by day, after a short doze, and for turning in sleep.
  Translated into Hindi, Malayalam and Tamil. `tests/test_bed_exit.py`.
- **Repositioning reminders (pressure-sore prevention)**: per resident *Needs turning every 2 / 3 / 4 / 6 hours*
  (Admin → Rooms → Edit; off by default, `thresholds.reposition_minutes`). The sensors restart the clock whenever the
  resident clearly changes position themselves (movement burst ≥ 25 %) or leaves the room; when the interval passes
  a **"Repositioning due"** warning opens. Staff record it with **🔄 Repositioned** on the door-QR check page (shown
  only for these residents) or by closing the alert ("Repositioned", "Resident turned by themselves", "Resident
  declined – will try again") – both close the alert and restart the countdown. Room cards show "🔄 Turn due in
  N min"; the handover lists who repositioned the resident and when. Translated into Hindi, Malayalam and Tamil.
- **Incident reports** (`carehub/incidents.py`, `/incident?id=…`): closing a fall, breathing or call alert offers
  "Write the incident report now?"; also *+ New incident report* in the room panel. Pre-filled with what CareHub knows
  (alert, who responded and how fast, closing note, where the sensors placed the resident and in what posture, heart
  rate and breathing 30 min before and after, staff on shift) – read-only. Staff tick what happened, injuries (head
  hit? conscious?), what was done (doctor / family informed at, hospital), possible causes and follow-up actions; it
  autosaves, lists in plain words what is still needed, then *draft → submitted → reviewed* (seniors review; a
  reviewed report is locked). Printable for the care file. Handover flags unfinished drafts; Analytics → **🩹 Falls**:
  count, hours of the day, places, residents who fell more than once. Scoped to the current resident and included in
  the move-out archive. API `/api/incidents[/{id}[/submit|/review]]`, `/api/incidents/falls`, `/api/incidents/meta`.
- **Hindi, Malayalam and Tamil** (`web/i18n.js`, 🌐 picker in the header, on the sign-in page and the family page;
  remembered per device): live monitor, alert names, emergency banner, *I'm going* / *Close alert* dialog and its
  reasons, room-check page, shifts, tour, sign-in, "who is responding" and the whole family page. Spoken alerts use the
  chosen language where the device has a voice for it. Close-alert reasons are **saved in English** (reports stay
  consistent) while staff's own words are kept as typed. Admin, Analytics, reports and the long Help page stay
  English. `tests/test_i18n.py` fails the build on any untranslated string, differing entries between languages or a
  lost `{placeholder}` (checked by deliberately breaking both). **Native-speaker review needed:**
  `docs/translations-review.md`. Fixed on the way: close-alert reasons for "no movement after fall" were registered
  under the wrong alert type, so staff got the generic list.
- **Long-term trends & slow-change detection** (`carehub/trends.py`): weekly activity, time in room, sleep, resting
  heart rate and breathing (00–05 h local) from the hourly roll-up, over 3/6/12 months (resident report → *Long-term
  trends*). The last 4 weeks are compared with the resident's own 8 weeks before; gradual decline is reported in plain
  words ("Activity has slowly dropped 30% over the last 4 weeks", "Sleeping about 1.2 h less per night", "Resting heart
  rate at night has crept up 7 bpm", "Spending more time in the room – possible withdrawal") in the report's summary
  and in Analytics → **📉 Slow changes**. Needs ≥ 8 weeks of data; experimental plain-ESP32 heart rate is never used;
  respects the current resident's move-in. `GET /api/rooms/{id}/trends?weeks=26`, `GET /api/trends`.
- **Performance at care-home scale** – measured with 300 rooms × 14 days at the real 15 s interval (24 M readings,
  1.8 GB): handover report 503 → **55 ms**, 7-day analytics ~4.7 s → **62 ms**, sensor loop 58 ms for all rooms.
  New hourly roll-up table `readings_hourly`, kept current on every reading (one upsert) and filled once from existing
  data on upgrade (24 M rows: 20 s); `vitals_summary` reads the exact partial first hour from raw readings and whole
  hours from the roll-up, respecting each room's move-in. Roll-ups are kept `server.rollup_days` (400) while raw
  readings still follow `retention_days`. Handover groups alerts/notes/checks per room once instead of scanning per room.
  `tests/test_rollup.py` proves the results equal a brute-force aggregate (odd windows, mid-hour move-in, backfill).
- **Change of resident (fixes data mixing between residents).** Data was stored per room, so a new resident in a
  room inherited the previous person's history, weekly report, FHIR export, sleep, notes – and the previous family's
  portal access. Now each stay is a *residency* (`residencies` table) and every per-room query in the store starts at
  the current resident's move-in (`Store._since`, all-room queries filtered by `_current`), so screens, reports and
  exports added later are covered too. Admin → Rooms → **🚪 Move out** (reason: moved / hospital / passed away /
  other): saves an owner-only archive of everything held about the resident (FHIR bundle, alerts, notes, room checks,
  sleep, family messages; no names in file names), closes their alerts, removes family access, empties the room and
  resets its live state; **🏠 Move in** starts the next stay. Empty rooms raise no alerts (only "sensor offline") and
  show as *Empty room*. Former residents' archives: Admin → System health. `tests/test_residents.py` checks 20 views,
  reports and exports for any trace of the previous resident.
- **Room checks (rounds) with door QR codes**: Admin → Rooms → **🖨 Door labels** prints a QR label per room
  (built-in encoder `web/qr.js`, no internet needed – all versions 1-10 verified with OpenCV's decoder, also decoded
  from a screenshot of the printed page). Staff scan it with the phone camera → `/check?room=…` → one tap:
  **Resident OK / Needs attention / Not in room** (+ note; "needs attention" also becomes a shift note).
  Interval per home (Admin → Home: every 120 min at night by default, optionally by day). Cards show
  "✓ checked 40 min ago · Asha" or "⏰ Room check due", a *Room checks due* counter filters them, overdue rooms sort
  up; the handover report lists each room's checks and flags "needed attention". `GET /api/rounds`,
  `GET|POST /api/rooms/{id}/checks`. The login redirect now keeps the page's query string.
- **Spoken alerts** on nurse-station screens (🗣 button): new emergencies are read aloud – "Emergency. Room 1 0 4.
  Joseph Fernandes. Fall detected." – and repeated every minute until someone taps *I'm going*.
**Beginner-friendly**
- **🚀 Getting started** checklist for admins on the dashboard, checked against the live system (rooms & residents,
  demo rooms replaced, a sensor reporting, sensor key, staff accounts, who gets alerted, phone alerts, HTTPS,
  off-site backup) – each step explained in one sentence with a *Do this →* button; disappears when all done.
  `GET /api/admin/checklist`.
- **🎓 First-visit tour** (4–5 steps highlighting counters, a resident card, alerts, Start shift, phone alerts);
  replay with *Show me around*.
- **❓ Help page** (`/help`, in every header): what to do when an alert comes, colours, shifts, phone alerts, families,
  FAQ, and a manager's setup guide – in plain words.
- Plain actions: **✋ I'm going** (acknowledge), **✔ Close alert…** with one-tap reasons per alert type
  ("Helped up – no injury", "Pressed by mistake", "Sensor false alarm"…) plus optional details instead of a blank prompt;
  "escalated L1" → "⏫ more staff alerted". Colour legend under the counters.
- Admin sections renamed in everyday words (Sensors, Who gets alerted, Alert limits, Home, floors & night hours…),
  each with a one-line explanation; escalation delays and reminders in **minutes** instead of seconds;
  raw JSON moved to *Advanced*.
- **Family portal** (`/family`, `carehub/family.py`): relatives see a calm daily summary of *their* resident – last
  night's sleep in words ("about 4.6 hours – a fair night"), 7-night chart, today's activity compared with the
  resident's own usual, "room monitoring is working" – and exchange messages with the care team. No live location,
  alerts or vital-sign numbers. Staff side in the room panel: invite (senior/admin, **consent confirmation required**,
  audited), devices with *Remove access*, message thread; 💬 badge on room cards and a live pop-up for new family
  messages. Security: one-time invite links (7 days) stored as SHA-256, exchanged for a separate `carehub_family`
  HttpOnly cookie (90 days, hashed, revocable) that no staff endpoint accepts; every family request bound to its room;
  invite guessing throttled; 30 family messages/day. `docker/Caddyfile.family-public`: optional internet gateway that
  passes only the family page through. `tests/test_family.py` (6).
- **On duty / shifts**: staff tap **⚪ Start shift** (header, every page) and pick their floor or all floors;
  **🟢 On duty** → *End my shift*. Shifts end themselves after 14 h. Push alerts now go to the people actually
  working: level 0 → on-duty staff of that floor (if none, everyone on duty), first escalation → everyone on duty,
  from `server.push_offduty_level` (2) → every subscribed phone incl. off duty. Nobody on duty → previous behaviour
  (home floor), so alerts never vanish. New escalation recipient **`@duty`** (SMS / voice to the on-duty staff's own
  phone, that floor first). Dashboard shows who is on duty; the handover report lists the shifts of the period.
  Shared screens can't start shifts (personal accounts only). API `GET /api/duty`, `POST /api/duty/start|end`.
**Security review fixes**
- **XSS in the admin panel from a forged ESP32 packet (high).** Node ids from UDP were placed inside inline
  `onclick="nodeCmd('…')"` handlers with HTML escaping only; the browser decodes `&#39;` back to `'` before running the
  handler, so a packet with node id `x');…//` ran script in an admin's browser (demonstrated on a scratch instance).
  Fixed twice: the server refuses node ids outside `[A-Za-z0-9_.:-]{1,40}`, and all 19 inline handlers now use
  `CH.js()` (JSON string literal, then HTML-escaped). Room ids are validated in `load_config` too (also raw-config edits).
- **Unauthenticated memory/thread exhaustion (medium):** `Content-Length: -1` made the server read until the client
  closed. Now 400 + connection closed. Idle connections time out after 75 s (SSE pings keep live screens open).
- **Admin could exfiltrate server secrets (medium):** integration headers `env:NAME`, off-site `user_env/password_env`
  and `ruview_token_env` come from the admin-editable config and could name `CAREHUB_ADMIN_TOKEN`, SMTP/Twilio/Telegram
  secrets, the backup passphrase… and send them to any URL. Such names are now refused (`config.CORE_SECRETS`).
- **Tokens in URLs and localStorage (medium):** kiosk/admin tokens are no longer accepted in `?token=` for people
  (only device endpoints: ingest, call, radar); a nurse-station token is exchanged once for an HttpOnly SameSite=Strict
  cookie (`POST /api/kiosk`, throttled) – live updates and CSV export no longer put it in the URL, page scripts never
  hold it. Old screens migrate automatically.
- Admin accounts need a password of 8+ characters (also when promoting someone to admin). Existing admins whose
  password is shorter are detected at sign-in (only then is the password known) and must change it before using Admin;
  the live monitor and alerts keep working meanwhile (`users.pin_weak`, migrated automatically).
- Staff names: the sign-in page no longer has to list them (`server.show_staff_on_login: false`); shared screens get
  the "who is responding?" names from the signed-in-only `GET /api/staff`, with a typed username as fallback.
- 500 responses no longer echo internal error text; files CareHub creates are owner-only (`umask 077`); startup warns
  when `CAREHUB_NODE_KEY` is not set. `tests/test_security.py` (10) covers each fix.

- **Encrypted off-site backups** (`carehub/offsite.py`): after each nightly backup an encrypted copy goes to WebDAV
  (Nextcloud/ownCloud/Synology/QNAP) and/or a mounted folder (USB disk, network share), keeping the last
  `server.offsite.keep` (30) there. Encrypted here before it leaves: scrypt(`CAREHUB_BACKUP_PASSPHRASE`) → AES-256-GCM
  in 1 MiB chunks with counter + final flag authenticated, so tampering, wrong passphrase and truncation are detected.
  Admin → Health shows off-site status + **Send latest off-site now**; `/health` has `last_offsite_hours`;
  `run.py --restore` reads `.tar.gz.enc` directly. Tested against a WebDAV server with Basic auth.
**Layout & usability**
- **Night mode**: dark, low-glare theme on every page – *auto* (dark during the facility's night hours, learned from
  the server), *night* or *day* via the 🌓 button; charts recolour, printing is always light. `web/theme.js` runs in
  `<head>`, so night screens never flash white.
- **Live monitor**: search by name or room (press `/`); **⚠️ Needs attention first** ordering (unanswered critical,
  critical, warning, offline, out of room) that re-sorts live; the counters at the top are filters (tap again to
  clear); new *Awake* filter; **Acknowledge – I'm going** right on an alerting room card; card shows who is responding.
- **Room panel**: action bar with that room's alerts (Acknowledge / Resolve), 🧍 Live 3D and 📄 Weekly report links,
  chart range 6 h / 24 h / 3 days.
- **Phones**: app-style tab bar at the bottom (Admin no longer scrolled off-screen), one-line header with icon buttons,
  counters and filters in single swipeable rows, compact emergency banner, alert list capped so rooms stay reachable,
  toasts above the tab bar. Fixed: the filter row made the page wider than the phone (room cards cut off).
- **FHIR R4 export for doctors** (`carehub/fhir.py`; resident report → **⬇ FHIR for doctor**;
  `GET /api/rooms/{id}/fhir?days=7[&type=transaction][&experimental=1]`): Patient, Device (states "not a medical
  device"), Conditions, hourly mean heart rate (LOINC 8867-4) and respiratory rate (9279-1) per local clock hour with
  count and range, nightly sleep duration (93832-4) – UCUM units, vital-signs category, stable resource ids.
  `type=transaction` can be POSTed to a FHIR server. Plain-ESP32 heart rate left out unless `experimental=1`.
  Senior/admin only, every export audited. Validated against the HL7 FHIR models (`fhir.resources` R4B) – not a
  runtime dependency.
- **Nurse-call, PA, corridor lights & Home Assistant** (`carehub/integrations.py`, Admin → 🔌 Nurse-call & PA):
  any number of HTTP integrations, each filtered by severity / alert type / floor.
  *events* mode sends one request per alert event (open, escalate, reminder, acknowledged, resolved) – pager or
  nurse-call gateways, PA / text-to-speech, Home Assistant webhooks; *light* mode switches a dome light or buzzer
  (Shelly/Tasmota relay) **on while an alert is unanswered and off when staff acknowledge** (or resolve), re-synced at
  start-up. URL/body templates ({room} {floor} {resident} {label} {message} …, URL-encoded / JSON-escaped), headers
  with `env:NAME` secrets, optional HMAC-SHA256 signature (`X-CareHub-Signature` over `<timestamp>.<body>`), 3 tries
  with back-off, ordered per integration, every attempt in the alert's notification log; presets and a **Test** button.
  Events come from one observer on the alert stream, so every path (rules, call button, escalation, staff) is covered
  and nothing is re-announced after a restart.
- **Inbound calls** `POST /api/call {"room","message","source"}` / `{"room","cancel":true}` (ingest token or login):
  an existing nurse-call panel, pull-cord gateway or Home Assistant button raises a critical call alert that escalates
  like the Room Node's button; a bedside reset resolves it.
- **Automatic backups** (`carehub/backup.py`): every night at `server.backup_time` (03:30), and at start-up if none is
  younger than 20 h – one owner-only `.tar.gz` with a consistent SQLite snapshot (online backup API, safe while
  CareHub writes), `facility.json`, calibration and the Web Push key; keeps `server.backup_keep` (14).
  Docker writes them to `./backups` on the host (bind mount), so they survive `docker compose down -v`.
  Admin → Health: last-backup badge (red after 36 h), **Back up now**, admin-only audited downloads.
  `/health` reports `last_backup_hours`. Restore: `python3 run.py --restore <file>` (checks the archive's entries and
  the database integrity first; current files kept as `*.before-restore-<time>`). Tested with a real Docker backup.
- **Web Push – critical alerts reach phones even when CareHub is closed** (`carehub/webpush.py`, needs HTTPS):
  VAPID (ES256) + RFC 8291 aes128gcm encryption written directly on `cryptography` (optional dependency, in the Docker
  image); checked byte-for-byte against the RFC 8291 test vector. Every escalation tier that includes the `dashboard`
  channel also pushes: first to staff of the room's floor (and staff without a floor), to everyone once it escalates.
  Dashboard button **📱 Get alerts on this device** subscribes and sends a test; expired subscriptions are removed
  automatically. Only real push services (Google, Apple, Mozilla, Microsoft) are accepted as endpoints – no SSRF.
  Server key: `data/vapid.pem` (0600). Optional `CAREHUB_VAPID_SUBJECT` (mailto:/https: contact for push services).
  iPhone: works from the Home Screen app (iOS 16.4+). API `GET /api/push`, `POST /api/push/{subscribe,unsubscribe,test}`.
**Security (Docker setup)**
- **First-time setup is locked**: before the first staff account exists, only a browser on the server itself, or
  someone with the **one-time setup code** from the server log (`docker compose logs carehub`, or
  `data/setup-code.txt`, mode 0600) gets admin. Before, anyone on the network was admin until an account existed.
  Code attempts are throttled (10 per 5 min per IP); the code and its file stop working once the first account exists.
  Login page asks for the code (`POST /api/setup`, HttpOnly SameSite=Strict cookie, 2 h).
- **Fix: `.env.example` gave every deployment a known admin password.** Comments sat on the same line as empty values
  (`CAREHUB_ADMIN_TOKEN=   # emergency admin access`), and Docker Compose takes the comment text as the value – so
  `CAREHUB_TOKEN`/`CAREHUB_ADMIN_TOKEN`/`CAREHUB_INGEST_TOKEN` equalled public comment strings. Comments are on their own
  lines now, and the server ignores any secret that starts with `#` (and warns about ones shorter than 12 characters).
  **If you created `.env` from an older template, recreate it.**
- `CAREHUB_TRUST_PROXY` defaulted to 1 in `.env.example`, so without the HTTPS proxy a client could fake its IP with
  X-Forwarded-For and dodge the login lockout – now 0 (set 1 only with the https profile).
- Container hardening in `docker-compose.yml`: read-only filesystem (+ small /tmp), `cap_drop: ALL`,
  `no-new-privileges`, 256 processes, 512 MB memory; still runs as non-root uid 1000.
  `CAREHUB_BIND=127.0.0.1` keeps port 8800 off the LAN when you use the HTTPS proxy.
- Responses send `X-Frame-Options: DENY` and `Referrer-Policy: same-origin`.
- **HTTPS profile run for the first time** (Caddy, local CA) on Docker Desktop: fixed `https://<ip>` failing with a TLS
  "internal error" – browsers send no SNI for IP addresses, so Caddy now uses `default_sni {$CAREHUB_IP}`. Verified:
  http → https redirect, `/ca.crt` download, certificate valid for the IP and the Mac's Bonjour name
  (`CAREHUB_HOST=<name>.local`), 8800 bound to 127.0.0.1, unauthenticated API/SSE refused through the proxy.

- **Rooms create themselves**: when a new ESP32 Room Node announces a room number that doesn't exist, CareHub adds the
  room (source `esp32`, floor guessed from the number: 101 → 1, 1203 → 12) and shows a notice on the dashboard; a
  demo (simulated) room with that number is switched to the real sensor. Rooms set to RuView/push/MQTT or nodes an
  admin assigned elsewhere are never touched. Setting: `server.esp32_auto_rooms` (Admin → Facility → Server).
- **Admin → Rooms → ⚡ Generate rooms**: create a whole range at once (prefix, from–to, floor, data source; existing
  rooms are skipped). API `POST /api/admin/rooms/generate {start,end,prefix,floor,source}`.
- **Several ESP32 nodes per room are fused** instead of picking one: largest movement, presence if any node sees
  someone, confidence-weighted breathing/heart rate from the nodes that agree (agreement raises confidence, a confident
  dissenter lowers it), and a node that loses the breathing rhythm can't raise a false apnea while another still sees
  breathing. `reading.nodes_used`. Emulator: `--suffix=-b` for a second node in a room.
- Fix (Docker Desktop / NAT): commands to nodes (ack LED, identify, reboot) went to the proxy's address and never
  arrived – now sent to the IP the node reports itself; Admin → Devices shows that IP.
- `CareHub.save_config()` (validate → backup → atomic write → reload) moved from the HTTP handler into the hub.
- **Firmware builds in Docker** (`firmware/docker/`, compose profile `firmware`, `bash firmware/docker-flash.sh`):
  merged `…-full.bin` (flash at 0x0) + `…-ota.bin` for esp32 / esp32s3 / esp32c3 in `firmware/dist/`.
  **First compile with the real ESP32 toolchain – all three targets build** (classic ESP32: 43 % flash, 19 % RAM).
- Fix (firmware): `Frame`/`Target` structs moved above the first function – the Arduino builder inserts
  auto-prototypes there, so `rbPop(Frame&)` failed to compile on the real toolchain.
- Fix (Docker): image failed to start when host files were owner-only (`-rw-------`, common on macOS) –
  explicit file modes in the Dockerfile. Image built and run on Docker Desktop; ESP32 UDP via the Mac's LAN IP verified
  with the emulator (~19 fps).
- Firmware not yet run on a real board (first attempt: the ESP32 didn't enumerate on USB – charge-only cable or hub).
  Classic ESP32 stays the default target; `firmware/README.md` → *Tested hardware / connecting a board later* has the
  checklist, including the node key and USB troubleshooting.
- **Resident report** (`/resident?room=101&days=7`, also 14 / 30 days): printable weekly report per resident for families,
  GPs and care reviews. Plain-language summary (concern / watch / good) comparing this period with the previous one:
  falls, other critical alerts, call-button use, short or worse sleep, poor nights, breathing pauses (suggests an apnoea
  assessment), restlessness, sleep-onset delay, average and resting heart rate shifts, faster breathing, lower activity,
  sensor gaps. KPI tiles with change vs previous period, daily charts (sleep, HR avg/min/max, breathing, activity and
  time in room), per-night sleep table, alerts with outcomes, time per zone, staff notes, "not a medical device" footer.
  Opened from the room panel (**📄 Weekly report**) and from each resident on the handover report.
- **Richer sleep metrics** in the nightly report: sleep onset and final wake time, time to fall asleep (latency),
  longest unbroken sleep, restlessness index (movement bursts per hour asleep).
- **Works with a plain ESP32 (Room Node)**: the report states how the room is measured (CSI / signal-strength only /
  not calibrated) and only concludes what that sensor supports – plain-ESP32 heart rate is shown as experimental and
  never used for findings; signal-strength-only nodes get no breathing findings.
- **Sleep without breathing data**: on ESP32 nodes without CSI, 15 min in the room with almost no movement at night now
  counts as asleep (actigraphy); nights are marked "estimated from stillness" (`sleep_method: movement`) and breathing
  pauses aren't counted. Uncalibrated nodes (presence unknown most of the night) give `status: no_presence_data`
  instead of a false "0 h asleep / poor sleep" alert.
- History no longer stores heart/breathing values below `min_confidence` (same filter the alert rules use), so charts
  and reports don't average low-confidence ESP32 heart-rate noise.
- API: `GET /api/rooms/{id}/summary?days=7`. Store: `daily()` per-day vitals per room.
- Tests: 57 (+5 sleep: timing/restlessness, stillness-sleep, day stillness, movement-only night, unknown presence;
  +4 report: resident report ×2, ESP32 room, confidence filter). End-to-end with `tools/esp32_emulator.py` in CSI and
  RSSI mode.

## 1.5.0 – 2026-11-29 (firmware 2.1.0)
- **RuView on a normal ESP32**: Room Node firmware can send RuView's ADR-018 CSI frames (magic 0xC5110001, 20-byte header
  + raw I/Q, ≤ 50 frames/s, first-word zeroing + flags like RuView's firmware) to a RuView sensing server – classic ESP32,
  S2, S3, C3. Runs alongside the CareHub stream (call button / radar keep working). Setup page: RuView IP, port, node id;
  status page shows frames sent. `firmware/carehub_node/ruview_frame.h` (portable serializer).
- `firmware/test/ruview_frame_test.{cpp,py}`: serializer output checked against an independent ADR-018 parser.
- `tools/ruview_frame_check.py`: decode/validate a node's RuView frames without RuView (frames/s, subcarriers, channel, RSSI).
- `firmware/flash.sh`: one-command install-build-flash-log for Mac/Linux.
- Firmware: no `constrain()` (type-deduction error on some cores).

## 1.4.0 – 2026-11-29 (firmware 2.0.0)
**CareHub Room Node 2.0 – one ESP32 firmware for every room** (`firmware/carehub_node`)
- WiFi CSI sensing (RSSI fallback) + optional HLK-LD2450 radar (auto-detected, UART1 on every ESP32 variant) +
  optional **call button** (bedside / bathroom pull-cord) + LED + buzzer, all chosen on the setup page.
- Call button → critical `call_button` alert immediately (escalates like any emergency); when staff **acknowledge**,
  CareHub sends `ack` to the node: steady LED + double beep ("help is coming"); resolving sends `clear`.
  A call still pending when CareHub restarts is raised again.
- Setup hotspot, password-protected settings page, **web firmware update (OTA)**, mDNS (`http://room101-a.local`),
  roaming between access points, auto-restart if WiFi is lost.
- UDP command channel 5601 (`ack | clear | identify | reboot`), only from the configured server and with the node key.
- `CAREHUB_NODE_KEY`: nodes without the key are ignored.
- Admin → ESP32 devices: features, uptime, free memory, radar status, CALLING state, button presses, Identify / Reboot.
- Build tooling: `firmware/platformio.ini` (esp32 / esp32s3 / esp32c3, OTA partition scheme), GitHub Actions workflow (`ci/github-workflow-firmware.yml`)
  compiling all targets + running server tests, `firmware/test/check.sh` host syntax check with API stand-ins,
  `firmware/README.md` (parts, wiring, flashing, LED meanings).

**Fixes**
- v1 radar bridge and CSI sketch: `Serial2` doesn't exist on ESP32-C3/C6 → UART1; BOOT button is GPIO9 on C3/C6.
- Radar ↔ vitals fusion: a measured person standing/walking outside the bed clears "asleep".
- One alert query per poll instead of two per room (scales to hundreds of rooms).
- Static files: path check now requires the web folder + separator (no `/web2/...` prefix escape).
- CSV exports neutralise spreadsheet formula injection from free-text notes.
- Config reload keeps a `--port` override.
- `server.show_staff_on_login: false` hides the staff list on the sign-in page (then type the username).
- Emulator speaks the v2 protocol (`--button-at`, `--key`) and listens for commands on 5601.

## 1.3.0 – 2026-11-29
- **mmWave radar positioning** (HLK-LD2450, ~$15, tracks up to 3 people): `firmware/carehub_ld2450_bridge` (ESP32 bridge with
  phone setup portal) → `POST /api/rooms/{id}/radar {targets:[{x,y,speed}]}` (mm, radar frame). CareHub converts to room
  metres using the radar's pose in the layout (new "mmWave radar" object; `mirror` option), ignores reflections through
  walls, and merges positions with **any** vitals source. Posture from zone + state (lying in bed area, sitting in chair
  area, walking by speed, fallen on alert). Live 3D shows measured people without "est." and draws the radar's coverage.
  `tools/radar_emulator.py` for testing.
- **Path-finding**: inferred walkers route around furniture (A* on a 10 cm grid, string-pulled).
- **24 h activity per room**: positions stored with the history (`positions` table); `GET /api/rooms/{id}/activity` →
  time in bed / chair / moving / bathroom / on the floor / out, posture totals, floor heatmap. Live 3D side card +
  "24 h heatmap" toggle; handover report shows time per place and flags "in bed > 90 % of the shift".
- **HTTPS profile**: `docker compose --profile https up -d` adds Caddy with a local CA (`http://<ip>/ca.crt` to trust it
  on phones) so browser notifications work on the LAN. `CAREHUB_TRUST_PROXY=1` → real client IPs for login lockout;
  session cookie gets `Secure` behind HTTPS.
- Live view always shows the current saved layout.

## 1.2.0 – 2026-11-29
**Live 3D room view** (`/live`, "Live 3D" tab), inspired by RuView's live pose skeleton view
- Every room as an animated 3D scene: bed, bedside table, wardrobe, en-suite bathroom, chair, table, door, window,
  TV/sofa/wheelchair/commode, the WiFi **sensor** and **router/AP**, with animated WiFi signal paths between them.
- People drawn as 17-keypoint (COCO) skeletons in their posture – standing, walking, sitting, lying in bed, fallen –
  breathing at the measured rate; glowing "sensing field" on the floor; walking trails; floor shadows;
  night tint and "Zz" for sleepers; pulsing red beacon over emergencies.
- All-rooms grid (nurse-station wall display) and a focus view with drag-to-rotate / zoom / top view / auto-rotate,
  vitals rhythm strips (drawn at the measured rates), movement history, alerts with acknowledge.
- Honest positioning: `estimated: inferred` (from sleep/fall/movement state, marked "est.") vs `sensor`
  (positions pushed by mmWave radar via `/api/ingest/{room}` `persons:[{x,y,posture}]`, or RuView pose with a position).
- Optional RuView pose: per room `"ruview_pose": true` fetches `/api/v1/pose/current`; raw keypoints shown in a side panel.
- **Layout editor** for admins (drag, add, rotate, resize, room size, "save to ALL rooms", reset to default);
  stored per room in `facility.json` (`rooms[].layout`).
- Simulator: activities last minutes (resting / moving), new demo events "sleep" and "walk"; falls wake the resident.

## 1.1.0 – 2026-11-29
**Staff & security**
- Personal staff accounts (name + PIN), roles nurse / senior / admin, 12 h sessions (HttpOnly cookie), lockout after 5 wrong PINs.
- Shared nurse-station screens: staff confirm name + PIN to acknowledge/resolve/add notes, so every action has a real name.
- Setup mode until the first admin exists; `run.py --create-admin`; change-PIN from the user menu; last-admin protection.
- Admin → Staff accounts tab. Admin link hidden for non-admins.

**Clinical workflow**
- Shift handover report (`/report`), printable, residents needing attention first, signature lines.
- Shift notes per room (dashboard room panel + report).
- Daily summary (email / Telegram / SMS / webhook) at a set time, plus "send now".
- Repeat reminders for unacknowledged critical alerts after the last escalation step (`escalation.repeat_critical_secs`, default 300 s).

**Mobile & reliability**
- Installable PWA (manifest, icons, service worker, offline page), pop-up notifications with vibration, phone layout.
- "Connection lost – NOT receiving alerts" banner + notification when live updates stop for 45 s.
- `GET /health` (public, no resident data), Docker healthcheck uses it, `HEARTBEAT_URL` dead-man's switch.
- Room updates are only pushed when something visible changes (plus a 15 s keep-alive); SSE `ping` events.
- Automatic database migration for v1.0 databases.

## 1.0.0 – 2026-11-29
First release: multi-room monitoring, rules engine (falls, HR, breathing, apnea, distress, inactivity, wandering, offline, poor sleep),
escalation + Telegram/SMS/voice/email/webhook, live dashboard, admin panel, analytics + CSV, RuView REST/MQTT, plain-ESP32 CSI
firmware + DSP, HTTP push, simulator, ESP32 emulator, Docker.
