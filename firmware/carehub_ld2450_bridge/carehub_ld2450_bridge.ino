/*
  CareHub mmWave radar bridge – HLK-LD2450 (24 GHz, tracks up to 3 people, ~$15) + any ESP32
  ------------------------------------------------------------------------------------------
  Gives the Live 3D view REAL positions (x/y in the room) instead of estimates. Works alongside whatever
  measures vitals in that room (RuView, CareHub ESP32 CSI sensor, simulator…).

  Wiring (LD2450 runs on 5 V, its UART is 3.3 V):
      LD2450 5V  -> ESP32 5V/VIN        LD2450 GND -> GND
      LD2450 TX  -> ESP32 GPIO16 (RX)   LD2450 RX  -> ESP32 GPIO17 (TX)
  Mounting: on a wall 1.5-2 m high, facing into the room, slightly tilted down. Then in CareHub:
      Live 3D -> room -> Edit layout -> add "mmWave radar", drag it to where it hangs, rotate so it faces
      into the room (rot 0 = mounted on the back wall facing the door). If left/right come out mirrored,
      set "mirror": true on that object (Admin -> Raw config).

  Setup: like the CSI sensor – hotspot "CareHub-Radar-XXXX" (password carehub123), choose WiFi, enter the
  room number, CareHub address (e.g. 192.168.1.20:8800) and the ingest token (CAREHUB_INGEST_TOKEN).
  Hold BOOT at power-on to re-run setup.

  Protocol (LD2450 datasheet): 30-byte frames  AA FF 03 00 | 3 x target(8 bytes) | 55 CC
  target = x(int16) y(int16) speed(int16) resolution(uint16), little-endian, sign in the MSB
  (MSB set = positive). x = lateral mm, y = distance mm, speed cm/s. An all-zero target = empty slot.
*/
#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#include <HTTPClient.h>

#define RADAR_RX 16
#define RADAR_TX 17
#define RADAR_BAUD 256000
#define SEND_MS 1000          // post rate (1 Hz is plenty for positions; CareHub polls every 5 s)
#define HEARTBEAT_MS 4000     // also post when nothing changed, so CareHub knows the radar is alive
#if defined(CONFIG_IDF_TARGET_ESP32C3) || defined(CONFIG_IDF_TARGET_ESP32C6)
#define BOOT_PIN 9
#else
#define BOOT_PIN 0
#endif
#define SETUP_AP_PASS "carehub123"
#define FW_VERSION "1.0"

Preferences prefs;
WebServer web(80);
DNSServer dns;
struct { String ssid, pass, host, room, token; } S;

HardwareSerial RadarSerial(1);       // UART1 exists on every ESP32 variant (Serial2 does not on C3/C6)
struct Target { int16_t x, y, speed; bool valid; };
Target targets[3];
uint32_t lastFrameMs = 0, frames = 0;

static int16_t decode(uint8_t lo, uint8_t hi) {           // LD2450 sign convention
  uint16_t raw = lo | (hi << 8);
  return (raw & 0x8000) ? (int16_t)(raw - 0x8000) : -(int16_t)raw;
}

void readRadar() {
  static uint8_t buf[30]; static uint8_t n = 0;
  while (RadarSerial.available()) {
    uint8_t b = RadarSerial.read();
    if (n < 4) {                                           // sync on header AA FF 03 00
      const uint8_t hdr[4] = {0xAA, 0xFF, 0x03, 0x00};
      if (b == hdr[n]) buf[n++] = b; else n = (b == 0xAA) ? (buf[0] = b, 1) : 0;
      continue;
    }
    buf[n++] = b;
    if (n == 30) {
      n = 0;
      if (buf[28] != 0x55 || buf[29] != 0xCC) continue;
      for (int i = 0; i < 3; i++) {
        const uint8_t *t = buf + 4 + i * 8;
        bool empty = true; for (int k = 0; k < 8; k++) if (t[k]) { empty = false; break; }
        targets[i].valid = !empty;
        if (!empty) { targets[i].x = decode(t[0], t[1]); targets[i].y = decode(t[2], t[3]); targets[i].speed = decode(t[4], t[5]); }
      }
      lastFrameMs = millis(); frames++;
    }
  }
}

// ---------------- settings + setup portal ----------------
void loadSettings() {
  prefs.begin("carehub-rd", true);
  S.ssid = prefs.getString("ssid", ""); S.pass = prefs.getString("pass", "");
  S.host = prefs.getString("host", ""); S.room = prefs.getString("room", ""); S.token = prefs.getString("token", "");
  prefs.end();
}
String esc(const String &s) { String o; for (char c : s) { if (c == '<') o += "&lt;"; else if (c == '"') o += "&quot;"; else if (c == '&') o += "&amp;"; else o += c; } return o; }
String nets;
void page() {
  String p = "<!DOCTYPE html><html><head><meta name=viewport content='width=device-width,initial-scale=1'><style>body{font-family:sans-serif;max-width:440px;margin:20px auto;padding:0 14px}"
             "label{display:block;margin:12px 0 4px;font-weight:600}input,select{width:100%;padding:10px;font-size:16px;box-sizing:border-box}button{margin-top:18px;width:100%;padding:12px;font-size:17px;background:#0f6f8f;color:#fff;border:0;border-radius:8px}</style></head><body>"
             "<h2>CareHub radar bridge</h2><form method=POST action=/save><label>WiFi network</label><select onchange=\"document.getElementsByName('ssid')[0].value=this.value\"><option value=''>-- choose --</option>" + nets +
             "</select><label>SSID</label><input name=ssid value=\"" + esc(S.ssid) + "\"><label>WiFi password</label><input name=pass type=password value=\"" + esc(S.pass) +
             "\"><label>Room number</label><input name=room required value=\"" + esc(S.room) + "\"><label>CareHub address (IP:port)</label><input name=host required placeholder='192.168.1.20:8800' value=\"" + esc(S.host) +
             "\"><label>Ingest token (CAREHUB_INGEST_TOKEN)</label><input name=token value=\"" + esc(S.token) + "\"><button>Save & connect</button></form></body></html>";
  web.send(200, "text/html", p);
}
void portal() {
  WiFi.mode(WIFI_AP_STA);
  int n = WiFi.scanNetworks();
  for (int i = 0; i < n && i < 25; i++) nets += "<option>" + esc(WiFi.SSID(i)) + "</option>";
  uint8_t m[6]; WiFi.macAddress(m); char ap[32]; snprintf(ap, sizeof(ap), "CareHub-Radar-%02X%02X", m[4], m[5]);
  WiFi.softAP(ap, SETUP_AP_PASS); dns.start(53, "*", WiFi.softAPIP());
  web.on("/", page);
  web.on("/save", HTTP_POST, []() {
    prefs.begin("carehub-rd", false);
    prefs.putString("ssid", web.arg("ssid")); prefs.putString("pass", web.arg("pass")); prefs.putString("room", web.arg("room"));
    prefs.putString("host", web.arg("host")); prefs.putString("token", web.arg("token")); prefs.end();
    web.send(200, "text/html", "Saved. Restarting…"); delay(1200); ESP.restart();
  });
  web.onNotFound([]() { web.sendHeader("Location", "http://192.168.4.1/"); web.send(302); });
  web.begin();
  Serial.printf("[setup] join %s (pass %s) -> http://192.168.4.1\n", ap, SETUP_AP_PASS);
  for (;;) { dns.processNextRequest(); web.handleClient(); delay(2); }
}

void setup() {
  Serial.begin(115200);
  RadarSerial.begin(RADAR_BAUD, SERIAL_8N1, RADAR_RX, RADAR_TX);
  pinMode(BOOT_PIN, INPUT_PULLUP);
  loadSettings();
  uint32_t t0 = millis(); bool held = true;
  while (millis() - t0 < 2000) { if (digitalRead(BOOT_PIN) == HIGH) { held = false; break; } delay(20); }
  if (held || S.ssid.isEmpty() || S.room.isEmpty() || S.host.isEmpty()) portal();
  WiFi.mode(WIFI_STA); WiFi.begin(S.ssid.c_str(), S.pass.c_str());
  uint32_t st = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - st < 45000) delay(200);
  if (WiFi.status() != WL_CONNECTED) portal();
  WiFi.setAutoReconnect(true);
  Serial.printf("[wifi] %s  ->  http://%s/api/rooms/%s/radar\n", WiFi.localIP().toString().c_str(), S.host.c_str(), S.room.c_str());
}

String lastBody; uint32_t lastSend = 0, lastPost = 0;
void loop() {
  readRadar();
  uint32_t now = millis();
  if (now - lastSend < SEND_MS || WiFi.status() != WL_CONNECTED) return;
  lastSend = now;
  String body = "{\"fw\":\"" FW_VERSION "\",\"targets\":[";
  bool first = true;
  if (now - lastFrameMs < 1500) {                          // stale radar = send nothing (CareHub then times out)
    for (int i = 0; i < 3; i++) if (targets[i].valid) {
      body += (first ? "" : ",") + String("{\"x\":") + targets[i].x + ",\"y\":" + targets[i].y + ",\"speed\":" + targets[i].speed + "}";
      first = false;
    }
  }
  body += "]}";
  if (body == lastBody && now - lastPost < HEARTBEAT_MS) return;
  if (now - lastFrameMs >= 1500) { Serial.println("[radar] no frames – check wiring/power"); return; }
  HTTPClient http;
  http.setTimeout(2000);
  http.begin("http://" + S.host + "/api/rooms/" + S.room + "/radar");
  http.addHeader("Content-Type", "application/json");
  if (S.token.length()) http.addHeader("Authorization", "Bearer " + S.token);
  int code = http.POST(body);
  if (code != 200) Serial.printf("[post] HTTP %d %s\n", code, http.getString().c_str());
  http.end();
  lastBody = body; lastPost = now;
}
