# AGENT.md – engineering handoff for CareHub

Read this first when you continue the project (new account, new engineer or a new AI session).
It records **what exists, why it is built this way, what is verified, and what to do next**.
User-facing docs are in `README.md`.

_Last updated: 2026-11-30 (v1.6.0, firmware 2.1.0). See `CHANGELOG.md` for what changed per version._

## 1. Goal
Scale the vitals sensing from [RuView](https://github.com/ruvnet/RuView) (WiFi CSI: heart rate, breathing,
sleep, presence, falls) from one room to a **whole old age home**: every resident monitored in their room,
a nurse-station dashboard, and **emergency alerts with escalation** for falls, abnormal heart rate, breathing
problems / apnea, bad sleep, wandering at night and sensor failure. Plus admin panels, easy analytics,
plain ESP32 + ordinary WiFi support, and Docker deployment.

## 2. Step-by-step plan & status

| # | Step | Status |
|---|---|---|
| 1 | Config model (`config/facility.json`): rooms → resident, per-resident thresholds, contacts, floors, escalation | ✅ done |
| 2 | Data sources: RuView REST, RuView MQTT, simulator | ✅ done (REST/MQTT not yet tested against real RuView, see §6) |
| 3 | Rules engine: HR/BR bands with sustain + hysteresis, apnea, fall, suspected fall, no-movement-after-fall, distress, inactivity, out-of-room at night, offline, multi-occupant | ✅ done, unit-tested |
| 4 | Sleep analysis (nightly report + poor-sleep alert) | ✅ done, unit-tested |
| 5 | Escalation + notifications (dashboard SSE, Telegram, Twilio SMS/voice, SMTP, webhook) | ✅ code done; channels not tested with real credentials |
| 6 | HTTP API + live dashboard | ✅ done, browser-tested (headless Chrome screenshots) |
| 7 | Admin panel (rooms, residents, thresholds, contacts, escalation, floors, devices, health, audit, raw JSON) | ✅ done, API-tested |
| 8 | Analytics (KPIs, insights, charts, vitals/sleep tables, response times, CSV export) | ✅ done, browser-tested |
| 9 | **Plain ESP32 on normal WiFi**: firmware + setup portal + CSI→vitals DSP + device admin + calibration + emulator | ✅ done; DSP tested with synthetic CSI + emulator end-to-end; **firmware not yet compiled/flashed** |
| 10 | HTTP push ingest for any device | ✅ done, tested |
| 11 | Docker (Dockerfile, compose with mqtt/ruview profiles, host-network override) | ✅ written, `docker compose config` validated; **image not yet built** (no Docker daemon in the build sandbox) |
| 12 | README + AGENT.md | ✅ |
| 13 | **v1.1** Staff accounts (PIN, roles, sessions, lockout, kiosk name+PIN), Admin → Staff | ✅ done, HTTP-tested |
| 14 | **v1.1** Shift handover report + shift notes + daily digest | ✅ done, tested |
| 15 | **v1.1** PWA (installable, notifications, offline page, phone layout), connection-lost warning | ✅ done, browser-tested (desktop + 390 px phone) |
| 16 | **v1.1** Reliability: repeat reminders, `/health`, heartbeat dead-man's switch, SSE throttle, DB migration | ✅ done, tested |
| 17 | **v1.2** Live 3D room view (`/live`): layouts, objects, WiFi paths, 17-keypoint skeleton postures, sensing field, editor | ✅ done, browser-tested (grid, focus, editor drag+save, phone) |
| 18 | **v1.3** mmWave radar positions (LD2450 bridge firmware, `/api/rooms/{id}/radar`, frame transform, posture from zone) | ✅ done, API + browser tested with emulator; **firmware not compiled** |
| 19 | **v1.3** A* path-finding for inferred walkers; 24 h activity (zones, heatmap, report flag); HTTPS (Caddy) profile | ✅ done; Caddyfile **not run** (no Caddy in sandbox) |
| 20 | **v1.4** Room Node 2.0 unified firmware (CSI + radar + call button + LED/buzzer, OTA, mDNS, commands) + server support | ✅ **compiled with the real toolchain in Docker (v1.6) for esp32/s3/c3**; protocol tested with emulator; **not yet flashed to hardware** (deferred by user 2026-11-30; classic ESP32 default; checklist in `firmware/README.md` → *Tested hardware*) |
| 21 | **v1.4** Fixes: Serial2/BOOT pin portability, radar↔sleep fusion, alert query per poll, static path check, CSV injection, port override | ✅ tested |
| 22 | **v1.5** RuView ADR-018 output from any ESP32 (classic too) + frame check tool + flash.sh | ✅ serializer tested vs independent parser; decoder tool tested; user flashing a classic ESP32 now (read `firmware/build.log` / `serial.log`) |
| 23 | **v1.6** Resident report (7/14/30 days, period-over-period observations, charts) + richer sleep metrics (onset, wake, latency, longest sleep, restlessness) | ✅ done, unit-tested (57 OK), browser-tested with a seeded 14-day DB; ESP32 CSI + RSSI rooms checked with the emulator (`sensing` notes, HR hidden, stillness-sleep fallback) |
| 24 | **v1.6** Auto rooms for new ESP32 nodes, bulk room generation, multi-node fusion, NAT-safe node commands | ✅ unit-tested (65 OK); Docker e2e: emulator → new room 901 created, identify command received through Docker Desktop |
| 25 | Field validation against clinical devices | ⏳ next (see §7) |

Verification at v1.6 handoff: **51 tests OK**. Browser: `/resident?room=101` on a seeded DB (worse week vs previous) shows
fall concern + 6 watch items, KPI deltas, 4 charts, sleep table; empty room shows "no complete sleep report"; drawer link
works; no console errors. Observation thresholds in `report._observations` are first guesses – tune with care staff.

Verification at v1.4 handoff: **48 tests OK** (+7 node/hardening). `sh firmware/test/check.sh` OK for all three sketches.
Emulator: call button → critical alert → ack/clear/identify received by the emulated node on UDP 5601; Devices tab shows it.
No ESP32 toolchain is reachable from the build sandbox or the user's Mac VM (network allowlist) – build on the Mac with
PlatformIO or via GitHub Actions.

Verification at v1.3 handoff: **41 tests OK** (+3 radar, +1 activity). Live run: radar emulator → room 101 shows 2 measured
people, zones/heatmap fill, handover shows time per place; fall → "no movement after fall" escalated automatically.

Verification at v1.2 handoff: **37 tests OK** (+7 scene tests). Browser: grid of 12 rooms, focus view walking /
lying / fallen, editor drag + add + save persisted to facility.json, 390 px phone layout, no JS errors.

Verification at v1.1 handoff: `python3 -m unittest discover -s tests` → **30 tests OK** (rules 19, ESP32 DSP 5,
auth/API integration 1 big flow + 2, report/escalation/health 3). Browser-tested: login → dashboard → kiosk ack
→ handover → admin staff, phone viewport, connection-lost banner after killing the server.

Verification at v1.0 handoff: **24 tests OK**. Live run with `--simulate`:
fall, apnea, tachycardia → critical alerts within ~1 min; ack/resolve; escalation levels; admin validation
(bad id / bad source rejected); ESP32 emulator → breathing 15/min and HR 68 bpm measured, apnea alert after
breathing stopped, suspected-fall alert after spike + stillness.

## 3. Architecture

```
sources (per room) ──reading──▶ RuleEngine.evaluate ──Finding[]──▶ CareHub._handle ──▶ Store (SQLite)
  ruview  RuViewRestSource                │                                  │            │
  esp32   Esp32Hub (UDP 5600, DSP)        └ RoomState (timers, sleep,        ├─▶ Bus (SSE) ─▶ dashboards
  mqtt    MqttHub (paho, optional)          motion history, status)          └─▶ Escalator.tick ─▶ Notifier
  push    /api/ingest/{room}                                                          (threads per send)
  simulate Simulator (scenarios)
Scheduler (same loop): sleep reports at facility.sleep_report_time, history purge every 6 h
```
* **One poll loop** (`CareHub.loop`, every `poll_interval_secs`, default 5 s) reads all rooms through a thread
  pool, so slow RuView servers don't block each other. History is downsampled to `history_interval_secs` (15 s).
* **Normalised reading** (see `sources.empty_reading`): `online, present, person_count, heart_bpm,
  breathing_bpm, heart_conf, breathing_conf, motion(0-100), fall(edge), distress, sleeping_hint`. Any field
  may be `None` = unknown. **Rules treat `None` as "no evidence"**: no alert, and no clearing either.
* **Alert lifecycle**: `open → acknowledged → resolved`. One active alert per (room, kind). Severity can go up
  (warning→critical restarts escalation). Warnings auto-resolve after `clear_secs` of normal data. **Criticals
  and acknowledged alerts never auto-resolve**; they get `condition_cleared=1` ("reading back to normal") and
  a person must resolve them with a note. Falls never auto-clear.
* **Escalation**: `escalation.<severity>` is a list of tiers `{after_secs, notify[], channels[]}`. `@floor`
  resolves to `floors[room.floor].contact`. Escalation stops once acknowledged.
* **Config editing**: admin writes go through `server._save`: validate with `load_config` on a temp file →
  back up to `config/backups/` → atomic replace → `hub.reload()` (hot, keeps live room state) → SSE `config`
  event makes dashboards reload.
* **Frontend**: three static pages + `common.js` (api helper with token prompt, SSE, canvas charts). No build
  step, no CDN (works on an offline LAN).
* **Stdlib only** on purpose: install on any Mac/Linux box or a Raspberry Pi with no `pip`. `paho-mqtt` is the
  only optional dependency.

### v1.1 additions to the architecture
* **Auth** (`carehub/auth.py`): `Auth.identify(bearer, cookie)` → `Principal(name, role, kind=user|token|setup)`.
  Order: session token → `CAREHUB_ADMIN_TOKEN` → `CAREHUB_TOKEN` → setup mode (no users and no env tokens).
  `server._principal(q, need)` enforces the role; `server._who(p, body)` decides the name recorded on alert actions
  and notes: personal login = that user; shared token = must send `username`+`pin` (HTTP 428 tells the UI to ask);
  setup mode = free text. PINs are PBKDF2-SHA256 200k rounds. Lockout is in memory (5 per user / 20 per IP per 5 min).
* **Tables added**: `users`, `sessions`, `care_notes`; alerts gained `last_notify_ts`, `reminders` via
  `Store._migrate()` (idempotent `ALTER TABLE`). Add future columns there too: never assume a fresh DB.
* **Report** (`carehub/report.py`): `build_report(hub, floor, hours)` is the single source for the handover page and the
  digest text (`digest_text`). Residents are sorted by worst alert severity, then number of flags.
* **Escalation reminders**: after the last tier, open criticals re-dispatch the last tier every
  `escalation.repeat_critical_secs` (the `escalation` section is now a dict of lists **plus** that number; code
  that iterates the section must skip non-lists).
* **Live updates**: room events only on visible change or every 15 s; the server emits `event: ping` every 15 s when
  idle; the dashboard treats 45 s without any event as "connection lost" (banner, beep, notification).
* **PWA**: `web/sw.js` caches only the app shell (network-first), never `/api/*`. `CH.notify()` uses
  `registration.showNotification`. True push while the app is closed would need Web Push (VAPID + crypto lib).
  It was not done to keep the stdlib-only rule; Telegram/SMS cover that case.

### v1.2 live view
* `carehub/scene.py`: `default_layout()`, `validate_layout()`, `anchors(layout)` (bed with head direction, bedside,
  chair, door, bathroom, wardrobe, table, centre), `SceneTracker.update(room, state, reading, active_alerts)` →
  `{layout, persons[], anchors, presence, offline}`. Called in `CareHub.poll_once`; exposed through `room_view()["scene"]`,
  SSE `room` events and `GET /api/live`. Person: `{id, x, y, heading(rad), posture, estimated: inferred|sensor, level,
  heart_bpm, breathing_bpm, keypoints?}`.
* Inference rules: fall alert (fall / suspected_fall / fall_no_movement) → `fallen`, position frozen where it happened;
  asleep → `lying` on bed; motion ≥ 25 (stay walking while ≥ 12) → `walking`; sitting up from bed → `sitting` at bedside;
  else `sitting` in chair; `person_count > 1` adds a visitor at the door; `present is None` and no breathing → nobody drawn.
* `web/scene3d.js`: own orthographic 3D canvas engine (no three.js, works offline): `View` (yaw/elevation/zoom, fit,
  project/unproject), `parts()` turns objects into shaded boxes (bed = frame+mattress+pillow+blanket+headboard, chair with
  backrest/arms, bathroom = translucent enclosure…), painter's sort by depth, COCO-17 posture templates animated with
  breathing / walking gait, `Animator` walks inferred walkers between anchors client-side and smooths transitions.
* Layout coordinates: metres, origin back-left, x = width, y = depth (towards the door), object x/y = centre, `rot` in
  90° steps. Rotation math is identical in Python (`anchors`) and JS (`rot2`). Keep it that way.

### v1.3 radar, activity, HTTPS
* Radar frame: LD2450 x = lateral mm, y = forward mm (sign in MSB, decoded on the bridge). `scene.radar_to_room()` uses the
  layout object `type: "radar"` (x, y, rot, optional `mirror`): room = pos + R(rot)·(x, y)/1000; rot 0 faces +y. Targets
  > 0.3 m outside the room are dropped (wall reflections). Stored in `hub.radar[room]` (6 s freshness) and merged in
  `CareHub.read_room()` into `persons_raw` for ANY source; an empty radar frame never clears presence (LD2450 loses still people).
* `SceneTracker` located branch: posture = alert fallen > lying if in bed footprint (+0.15 m) and asleep/still > sitting
  in a seat (+0.2 m) and still > walking if speed ≥ 15 cm/s or motion > 25 > standing. Heading from track movement.
* `positions` table written with each history sample (zone: bed/chair/bathroom/room/floor/out/offline/unknown);
  `CareHub.activity()` integrates durations (gaps capped at 3 samples) + 0.25 m heatmap.
* Path-finding is client-side only (`Scene3D.findPath`), furniture in `SOLID` inflated by 0.2 m; keep `SOLID` in sync
  with `scene.SOLID`.
* Behind Caddy: `CAREHUB_TRUST_PROXY=1` makes `_ip()` use X-Forwarded-For. Don't set it when 8800 is exposed directly
  (clients could spoof the header to dodge IP lockout; per-user lockout still applies).

### v1.4 Room Node protocol (firmware/carehub_node ↔ carehub/esp32.py)
* Node → CareHub UDP 5600, every 0.5 s (immediately on a button press):
  `{"v":2,"node","room","mode":"csi|rssi","fw","mac","btn":<presses since boot>,"calling":bool,"key"?,
  "r"?:[[x_mm,y_mm,speed_cms]…] (LD2450, radar frame),"radar_fault"?,"stat"?:{up,heap,rssi,ip,feat} (every 10 s),
  "f":[[t_ms,rssi,g0..g7]…]}`. v1 packets (no btn/r/stat) still work.
* `Esp32Hub.ingest`: rejects packets without `CAREHUB_NODE_KEY` (when set); `btn` increase over the stored baseline
  → `on_button`; first packet with `calling:true` (CareHub restarted mid-call) → `on_button`; `r` → `on_radar`.
  Callbacks run outside the hub lock. `CareHub.rooms_for_node()` = rooms listing the node in `esp32.nodes`, else the
  announced room – **independent of the room's vitals source**, so a node can add radar/button to a RuView room.
* `call_button` alerts are opened by `CareHub._node_button` (one active per room), never auto-cleared.
  `CareHub.alert_changed()` (called from the ack/resolve API) sends `ack` / `clear` to the room's nodes.
* CareHub → node UDP 5601: `{"cmd":"ack|clear|identify|reboot","key"?}`; node accepts only from the configured server IP.
* Firmware stores settings in NVS namespace `carehub`; `/config` + `/update` use HTTP basic auth (`admin` / admin password).
  Partition scheme must have two OTA slots (min_spiffs).

### v1.5 RuView compatibility (classic ESP32)
* RuView's firmware targets ESP32-S3 (C6/C5 research); classic ESP32 isn't mentioned. Its wire format (ADR-018) is simple:
  `<IBBHIIbbBB` header (magic 0xC5110001, node id, n_ant, n_sub, freq MHz, seq, rssi, noise, ppdu, flags) + raw
  `wifi_csi_info_t.buf`. Classic ESP32 CSI buffers have the same LLTF/HT-LTF/STBC layout, so the node forwards them
  unchanged. Implemented in `ruview_frame.h` (pure C, unit-testable); callback copies into a 12-slot queue (20 ms cap),
  `loop()` serializes + sends. n_ant = 1, ppdu = 0, flags bit0 = rx_ctrl.cwb, bit2 = stbc, bit5 = first word zeroed.
* Unverified on hardware: RuView server acceptance of classic-ESP32 frames + vitals accuracy. If RuView rejects them,
  check its `esp32_parser.rs` expectations (e.g. subcarrier count 64/128/192) and adjust `ruview_capture` (e.g. send
  LLTF only by truncating len to 128).

## 4. Key decisions & reasons
1. **Room-level, single-occupancy assumption.** RuView reports vitals per sensing server, only with exactly one
   person present. So the unit of monitoring is the *room*, mapped 1:1 to a resident. Readings with
   `person_count > 1` suppress vitals rules and raise an info alert at night.
2. **Sustain timers before alerting** (warn 120 s, critical 45 s, apnea 20 s): WiFi vitals are noisy, and
   alarm fatigue is the main failure mode of monitoring systems. Tunable per resident.
3. **Confidence gating** (`min_confidence` 0.5) on HR/BR: low-confidence values are shown nowhere in rules.
4. **Plain-ESP32 path = CareHub's own DSP** (not RuView firmware), so classic ESP32-WROOM/C3 boards on the
   existing router work. Firmware pings the gateway at 20 Hz to force frames, filters CSI to the AP's BSSID,
   sends 8 subcarrier-group mean amplitudes per frame (UDP JSON, batched every 500 ms). Server:
   motion = peak 1-s frame-to-frame change vs a still baseline; breathing = Hann-windowed DFT peak
   0.1–0.5 Hz on the 3 highest-variance groups, 45 s window, cached 10 s; confidence = peak-to-median
   noise-floor ratio (noise gives ~3–8, real rhythm 30+); heart = 0.8–2.0 Hz after a 1.5 s high-pass,
   confidence **capped at 0.7** (experimental); apnea = breathing-oscillation amplitude in the last 15 s
   drops below 25 % of the learnt level; presence = motion, breathing peak, or deviation from the
   **calibrated empty-room signature**. **Uncalibrated + no evidence → presence `None`, not False**, to avoid
   false "out of room at night" alerts for a very still sleeper.
5. **Sensor time is re-anchored** to server time per packet batch (re-anchors if drift > 2 s / node reboot).
6. **Secrets only in env vars**, never in `facility.json` (which the admin UI edits and backs up).
7. `--simulate` / `CAREHUB_SIMULATE=1` only replaces **ruview/mqtt** rooms; esp32/push rooms stay live, so a
   demo can mix the simulator and real or emulated sensors.

## 5. How to work on it
```bash
python3 run.py --simulate -v                       # dev server on :8800 (verbose logs)
python3 -m unittest discover -s tests -v           # 30 tests: rules, sleep, lifecycle, ESP32 DSP, auth/API, report
python3 run.py --create-admin yourname             # first admin account (or Admin → Staff while in setup mode)
python3 tools/esp32_emulator.py --rooms 104 --event apnea --at 90   # fake sensor (fall|apnea|leave|tachypnea|tachycardia)
docker compose up -d --build && docker compose logs -f
```
* New alert type: add to `rules.ALERT_KINDS`, emit a `Finding` in `RuleEngine.evaluate`, add a test.
  Escalation and UI pick it up automatically (labels come from `/api/kinds`).
* New data source: return the normalised reading dict, wire it in `CareHub.read_room`, allow it in
  `config.load_config` (source validation) and add it to `SOURCES` in `web/admin.html`.
* New threshold: add to `defaults.thresholds` in `facility.json` plus a label in `THR_HELP` (admin.html).
  Per-room overrides work automatically.
* Times: night window / sleep report use the **server's local clock**. In Docker set `TZ`.

8. **Personal PIN accounts instead of shared tokens (v1.1)**: an audit trail with real names is needed for incident
   review and to measure response times per shift. Shared screens stay convenient (token login) and still record a
   person via name + PIN at the moment of action.
9. **Unacknowledged criticals never go quiet (v1.1)**: after the last escalation step a reminder repeats every 5 min.

10. **Live view never fakes precision (v1.2)**: inferred people are tagged "est." and the side panel says how the position
    was obtained. Waveforms are labelled as drawn at the measured rate, not raw signals.

## 6. Known limitations / risks (be honest with users about these)
* **Not a medical device.** No clinical validation yet. HR from plain ESP32 is experimental.
* RuView REST field names are read tolerantly (`heart_bpm|heart_rate_bpm|heartrate_bpm`,
  `breathing_bpm|breathing_rate_bpm`, `edge-vitals: fall_detected, present|presence, n_persons`), based on
  RuView's docs. **Verify against a live RuView server** (`curl -H "Authorization: Bearer …" :3000/api/v1/vital-signs`)
  and adjust `RuViewRestSource.read` if needed.
* RuView's MQTT **state-topic names are not documented**; the `topic_template` is a placeholder until checked
  with `mosquitto_sub`.
* ESP32 firmware written against Arduino-ESP32 2.x/3.x APIs (`esp_wifi_set_csi*`, `esp_ping`). **Not yet
  compiled**. First thing to do with hardware: compile for ESP32 + ESP32-S3 + C3, check the `[csi] enabled`
  serial line and ~20 fps in Admin → Devices.
* The suspected-fall heuristic (spike ≥ 60 % then ≤ 3 % for 30 s) is tuned on the emulator only. Expect to tune it
  with real falls onto a mattress/mannequin. RuView's own fall event is preferred when available.
* Sleep staging is simple (asleep = present + still + breathing 8–20 for 5 min, like RuView's
  `someone_sleeping`). There are no REM/deep stages.
* Single process + SQLite: measured v1.6 with 300 rooms / 24 M readings – every page < 100 ms, sensor loop 58 ms.
  Aggregates over many rooms must use `readings_hourly` (see `vitals_summary`), not raw readings. The DSP cost is
  ~15–20 ms per ESP32 room per 10 s.
* Live view: inferred walkers move between furniture anchors on straight lines (may clip furniture); positions are
  only real with radar/pose input. RuView pose keypoint coordinate frame is undocumented, so they're drawn only as a 2D panel.
* Browser notifications require HTTPS (or localhost). Plain `http://192.168.x.x` phones won't get pop-ups, so a
  reverse proxy with TLS is needed for that (README → Phones). Notifications don't arrive when the app is fully closed.
* Setup mode (no accounts yet) needs the one-time code from the log unless the TCP peer is loopback (v1.6).
  Under Docker Desktop the host browser is *not* loopback – it needs the code too.
* Security review v1.6 (see CHANGELOG): XSS via node ids, negative Content-Length, secret exfiltration via config env
  refs, tokens in URLs. Rules for new code: never put data into inline on*="" handlers except via `CH.js()`; names of
  environment variables read from facility.json go through `config.config_env()`; ids that reach headers/files/URLs
  are validated where they enter. Residual: setup mode trusts a loopback peer (DNS-rebinding window until the first
  account exists); staff list on the login page helps username guessing (`server.show_staff_on_login: false`).
* Family portal: separate cookie/session table on purpose – never let `auth.identify` accept `carehub_family`.
  Anything added to `family.summary` is visible to relatives: keep it coarse (no alerts, location, vitals).
* Data is stored per room; residencies scope it per person. New per-room queries must go through `Store._since`
  (or `_current` for all-room queries) – test_residents.py will catch leaks into the next resident's views.
* Resident photos (`carehub/photos.py`): files in `data/photos/{room}_{residency_start}.jpg` (0600, never under
  `web/`), served only via `/api/rooms/{id}/photo` to staff. Never add a photo URL to `family.summary`.
* UI text on staff/family screens goes through `CH.t()` / `T()` with keys in `web/i18n.js` (all of hi/ml/ta) –
  `test_i18n.py` fails otherwise. Server-generated phrases shown to families must be listed there too.
* Login lockout counters are in memory (reset on restart). Sessions are server-side in SQLite (revoked on PIN change/disable).
* SSE pushes a `room` event per room per poll: fine on a LAN; consider throttling for 500+ rooms.

## 7. Next steps (prioritised)
1. **Hardware bring-up of Room Node 2.0**: builds now pass (`bash firmware/docker-flash.sh`, v1.6). Flash, check the
   serial log for `[csi] enabled` (else the node falls back to RSSI and says so on its status page). Flash 2–3 boards, test setup portal, call button + ack LED, radar sign/mirror,
   OTA upload, fps; calibrate; compare breathing with manual counts and HR with a pulse oximeter → `docs/validation.md`.
2. **Point a real RuView server** at one room and confirm the REST field mapping (§6).
3. **Build and run the Docker image** on the target server (`docker compose up -d --build`); check `/health`,
   volumes, UDP 5600 from sensors; create the first admin with `docker compose exec … --create-admin`.
4. **HTTPS on the LAN** (Caddy reverse proxy + internal CA, or a real domain), so phone notifications work.
   Consider adding a `caddy` profile to docker-compose.
5. Turn on Telegram + Twilio + HEARTBEAT_URL with real credentials, then run a fire drill: a simulated fall at night, with
   timing for each escalation tier and the reminder.
6. Web Push: done in v1.6 (`carehub/webpush.py`, no pywebpush). Still to verify on real phones (Android Chrome,
   iPhone Home Screen app) through the Caddy HTTPS profile.
7. Integrations: nurse-call / PA / lights / Home Assistant done in v1.6 (`carehub/integrations.py`, inbound `/api/call`).
   FHIR R4 export done in v1.6 (`carehub/fhir.py`). Not done: ESPA 4.4.4 serial paging (needs a serial gateway).
8. Sleep: REM/deep estimate from RuView `dream-stage` cog when available. (Restlessness, latency, onset/wake and the
   weekly resident report are done in v1.6.) Optional: email the resident report to family contacts monthly.
9. Multi-node rooms: fusion done in v1.6 (`Esp32Hub._fuse`); tune tolerances with real boards.
10. Radar: compile + flash `carehub_ld2450_bridge`, verify sign/mirror on real hardware, tune posture thresholds; consider
    LD2450 + vitals fusion (radar says out of bed → clear "asleep"); radar-based fall cue (target drops/vanishes mid-room).
    Caddy profile now runs (v1.6, Docker Desktop); still to confirm on a phone: CA install, live updates (SSE) and
    notifications after signing in.
11. High availability: second CareHub instance or a hot standby with SQLite replication (Litestream). Nightly
    backups + restore exist since v1.6 (`carehub/backup.py`); off-site copy is still manual.

## 8. File map
| Path | Purpose |
|---|---|
| `run.py` | CLI entry (`--simulate`, `--config`, `--port`, `-v`) |
| `carehub/app.py` | `CareHub` orchestrator, `Bus` (SSE pub/sub), alert lifecycle, sleep scheduler, ingest, views |
| `carehub/rules.py` | `RuleEngine`, `Timer`, `RoomState`, `ALERT_KINDS`, `analyze_sleep`, `night_window` |
| `carehub/esp32.py` | `Esp32Hub` UDP listener, per-node buffers, calibration, DSP helpers |
| `carehub/sources.py` | `RuViewRestSource`, `MqttHub`, `Simulator`, `SCENARIOS`, parsing helpers |
| `carehub/notify.py` | channel senders, `Notifier` (recipient resolution), `Escalator` |
| `carehub/store.py` | SQLite schema + queries (readings, alerts, sleep_reports, notifications, audit, analytics) |
| `carehub/server.py` | `ThreadingHTTPServer` handler: static, staff API, admin API, SSE, CSV export, ingest |
| `carehub/config.py` | `load_config`, `Room`, `Config` |
| `carehub/auth.py` | PIN hashing, `Auth` (login, lockout, identify), `Principal`, roles |
| `carehub/report.py` | `build_report` (handover), `digest_text` (daily summary), `build_resident_report` + `_observations` (v1.6) |
| `web/resident.html` | printable 7/14/30-day resident report |
| `web/login.html`, `web/report.html` | sign-in page; printable shift handover |
| `web/manifest.webmanifest`, `web/sw.js`, `web/offline.html`, `web/icon-*.png` | installable mobile app (PWA) |
| `CHANGELOG.md` | per-version changes |
| `carehub/scene.py` | room layouts, anchors, posture/position inference |
| `web/live.html`, `web/scene3d.js` | live 3D room view + layout editor; canvas 3D engine; A* path-finding |
| `firmware/carehub_node/` | **Room Node 2.0** unified firmware (CSI/RSSI + LD2450 + call button + LED/buzzer, OTA, commands) |
| `firmware/platformio.ini`, `firmware/README.md`, `firmware/test/` | build config (esp32/s3/c3), user guide, host syntax check + API stand-ins |
| `ci/github-workflow-firmware.yml` | CI: compile firmware for 3 targets, run server tests – copy to `.github/workflows/` (the remote file tool can't write `.github` on the user's Mac) |
| `firmware/carehub_ld2450_bridge/`, `firmware/carehub_esp32_csi/` | legacy v1 single-purpose sketches (kept, fixed for C3) |
| `tools/radar_emulator.py` | fake radar bridge for testing |
| `tools/ruview_frame_check.py` | decode/validate ADR-018 frames from a node on UDP 5005 |
| `firmware/carehub_node/ruview_frame.h`, `firmware/flash.sh` | ADR-018 serializer; one-command build + flash + log |
| `docker/Caddyfile` | HTTPS reverse proxy with local CA (`--profile https`) |
| `web/index.html` | live monitor · `web/admin.html` admin · `web/analytics.html` analytics · `web/common.js` · `web/app.css` |
| `firmware/carehub_esp32_csi/` | Arduino sketch for any ESP32 (setup portal, CSI, ping, UDP) |
| `tools/esp32_emulator.py` | fake ESP32 sensors with events |
| `tests/` | `test_rules.py` (24), `test_esp32.py` (5), `test_auth_api.py` (3), `test_report.py` (7), `test_rooms_auto.py` (5), `test_setup_lock.py` (4), `test_webpush.py` (6), `test_backup.py` (5), `test_integrations.py` (8), `test_fhir.py` (4), `test_offsite.py` (3), `test_security.py` (13), `test_duty.py` (4), `test_family.py` (6), `test_checklist.py` (1), `test_rounds.py` (4), `test_residents.py` (3), `test_rollup.py` (3), `test_trends.py` (4), `test_i18n.py` (4), `test_incidents.py` (5), `test_reposition.py` (4), `test_bed_exit.py` (3), `test_photos.py` (3), `test_esp32.py` +3 (fusion, commands), `test_scene.py` (10), `test_node.py` (7) |
| `Dockerfile`, `docker-compose.yml`, `docker-compose.host.yml`, `docker/` | container deployment |
| `config/facility.json` | example facility: 12 rooms, 2 floors |
