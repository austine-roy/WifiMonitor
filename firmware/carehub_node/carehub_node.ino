/*
  CareHub Room Node 2.0 – one firmware for every resident room
  =============================================================
  Runs on any ESP32 (ESP32 / S2 / S3 / C3 full features; C6 and others in RSSI mode).

  What one node can do (each part optional, chosen on the setup page):
   1. WiFi sensing   – joins the care home's normal WiFi, pings the router ~20x/s and streams Channel State
                       Information (CSI) to CareHub, which computes presence, movement, falls, breathing and
                       (experimental) heart rate. Boards/cores without CSI fall back to RSSI (presence + movement).
   2. mmWave radar   – HLK-LD2450 on UART (5V, GND, TX->RX pin, RX->TX pin): real x/y positions of up to 3 people
                       for the Live 3D view. Detected automatically.
   3. Call button    – a push button between a GPIO and GND (bedside / bathroom pull-cord). Pressing it raises a
                       critical "call button" alert at once. The LED blinks until a nurse acknowledges in CareHub,
                       then stays on ("help is coming") and the buzzer chirps.
   4. LED + buzzer   – status feedback.

  Setup (no programming per room): power the board → join hotspot "CareHub-Setup-XXXX" (password carehub123) →
  choose the WiFi, enter room number, sensor name, CareHub IP (blank = broadcast on the LAN) → Save.
  Later: http://<node-ip>/ shows status; /config and /update (firmware upload) need the admin password set during
  setup (user "admin"). Hold BOOT for 2 s at power-on to reopen the setup hotspot.

  Build: Arduino IDE (board "ESP32 Dev Module" etc., Partition Scheme "Minimal SPIFFS (1.9MB APP with OTA)") or
  PlatformIO: `cd firmware && pio run -e esp32 -t upload` (see firmware/README.md).
*/

#include <WiFi.h>
#include <WiFiUdp.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#include <ESPmDNS.h>
#include <Update.h>
#include "esp_wifi.h"
#include "ping/ping_sock.h"
#include "lwip/ip_addr.h"
#include "ruview_frame.h"

#define FW_VERSION      "2.1.0"
#define SETUP_AP_PASS   "carehub123"
#define PING_HZ         20
#define SEND_MS         500
#define CMD_PORT        5601
#if defined(CONFIG_IDF_TARGET_ESP32C3) || defined(CONFIG_IDF_TARGET_ESP32C6) || defined(CONFIG_IDF_TARGET_ESP32H2)
#define BOOT_PIN        9      // BOOT button on C3/C6 boards
#else
#define BOOT_PIN        0
#endif
#define GROUPS          8
#ifndef LED_BUILTIN
#define LED_BUILTIN     2
#endif

#if defined(CONFIG_IDF_TARGET_ESP32) || defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32C3) || defined(CONFIG_IDF_TARGET_ESP32S2)
#define HAS_CLASSIC_CSI 1
#else
#define HAS_CLASSIC_CSI 0
#endif

// ------------------------------------------------------------------ settings
// Types used in function signatures must be declared before the first function: the Arduino builder inserts
// auto-generated prototypes there (the host check in firmware/test can't see this).
struct Frame { uint32_t t; int8_t rssi; uint16_t g[GROUPS]; };
struct Target { int16_t x, y, speed; bool valid; };

struct Settings {
  String ssid, pass, host, room, node, key, admin;
  String rvHost;                // RuView sensing server IP ("" = off)
  uint16_t rvPort;              // RuView UDP port (5005)
  uint8_t rvId;                 // RuView node id (0-255, unique per RuView server)
  uint16_t port;
  bool csi, radar;
  int8_t radarRx, radarTx, btnPin, ledPin, buzzPin;
} S;

Preferences prefs;
WebServer web(80);
DNSServer dns;
WiFiUDP udp, cmdUdp;
bool portalMode = false;

void loadSettings() {
  prefs.begin("carehub", true);
  S.ssid = prefs.getString("ssid", "");  S.pass = prefs.getString("pass", "");
  S.host = prefs.getString("host", "");  S.port = prefs.getUShort("port", 5600);
  S.room = prefs.getString("room", "");  S.node = prefs.getString("node", "");
  S.key = prefs.getString("key", "");    S.admin = prefs.getString("admin", "");
  S.csi = prefs.getBool("csi", true);    S.radar = prefs.getBool("radar", true);
  S.radarRx = prefs.getChar("rrx", 16);  S.radarTx = prefs.getChar("rtx", 17);
  S.btnPin = prefs.getChar("btn", -1);   S.ledPin = prefs.getChar("led", LED_BUILTIN);
  S.buzzPin = prefs.getChar("buzz", -1);
  S.rvHost = prefs.getString("rvh", ""); S.rvPort = prefs.getUShort("rvp", 5005); S.rvId = prefs.getUChar("rvi", 1);
  prefs.end();
  if (S.node.isEmpty()) {
    uint8_t m[6]; WiFi.macAddress(m);
    char b[24]; snprintf(b, sizeof(b), "node-%02x%02x%02x", m[3], m[4], m[5]); S.node = b;
  }
}

void saveSettings() {
  prefs.begin("carehub", false);
  prefs.putString("ssid", S.ssid); prefs.putString("pass", S.pass); prefs.putString("host", S.host);
  prefs.putUShort("port", S.port); prefs.putString("room", S.room); prefs.putString("node", S.node);
  prefs.putString("key", S.key);   prefs.putString("admin", S.admin);
  prefs.putBool("csi", S.csi);     prefs.putBool("radar", S.radar);
  prefs.putChar("rrx", S.radarRx); prefs.putChar("rtx", S.radarTx); prefs.putChar("btn", S.btnPin);
  prefs.putChar("led", S.ledPin);  prefs.putChar("buzz", S.buzzPin);
  prefs.putString("rvh", S.rvHost); prefs.putUShort("rvp", S.rvPort); prefs.putUChar("rvi", S.rvId);
  prefs.end();
}

// ------------------------------------------------------------------ outputs (LED / buzzer)
enum LedMode { LED_SETUP, LED_CONNECTING, LED_RUN, LED_CALL, LED_ACKED, LED_IDENTIFY };
LedMode ledMode = LED_CONNECTING;
uint32_t ledUntil = 0;

void led(bool on) { if (S.ledPin >= 0) digitalWrite(S.ledPin, on ? HIGH : LOW); }
void beep(uint16_t ms) {
  if (S.buzzPin < 0) return;
  digitalWrite(S.buzzPin, HIGH); delay(ms); digitalWrite(S.buzzPin, LOW);
}
void updateLed(uint32_t now) {
  if ((ledMode == LED_ACKED || ledMode == LED_IDENTIFY) && now > ledUntil) ledMode = LED_RUN;
  switch (ledMode) {
    case LED_SETUP:      led((now / 150) % 2); break;
    case LED_CONNECTING: led((now / 500) % 2); break;
    case LED_CALL:       led((now / 100) % 2); break;              // fast flicker: call not yet answered
    case LED_ACKED:      led(true); break;                         // steady: help is coming
    case LED_IDENTIFY:   led((now / 60) % 3 == 0); break;
    default:             led(now % 3000 < 40); break;              // short blink every 3 s
  }
}

// ------------------------------------------------------------------ frame ring buffer (CSI or RSSI)
#define RB_SIZE 256
static Frame rb[RB_SIZE];
static volatile uint16_t rbHead = 0, rbTail = 0;
static portMUX_TYPE rbMux = portMUX_INITIALIZER_UNLOCKED;
static uint8_t apMac[6] = {0};
static bool csiActive = false;
static volatile uint32_t csiCount = 0;

// RuView (ADR-018) output: raw CSI frames queued in the WiFi callback, sent from loop()
#define RVQ 12
static RuviewRaw rvq[RVQ];
static volatile uint8_t rvHead = 0, rvTail = 0;
static volatile bool rvEnabled = false;
static volatile uint32_t rvLastMs = 0, rvDropped = 0;
static uint32_t rvSeq = 0, rvSent = 0;
IPAddress rvIp;

static void rbPush(const Frame &f) {
  portENTER_CRITICAL(&rbMux);
  uint16_t next = (rbHead + 1) % RB_SIZE;
  if (next == rbTail) rbTail = (rbTail + 1) % RB_SIZE;
  rb[rbHead] = f; rbHead = next;
  portEXIT_CRITICAL(&rbMux);
}
static bool rbPop(Frame &f) {
  bool ok = false;
  portENTER_CRITICAL(&rbMux);
  if (rbTail != rbHead) { f = rb[rbTail]; rbTail = (rbTail + 1) % RB_SIZE; ok = true; }
  portEXIT_CRITICAL(&rbMux);
  return ok;
}

#if HAS_CLASSIC_CSI
// LLTF: 64 subcarriers ordered [0..31, -32..-1], 2 bytes each (imag, real). Data carriers +1..+26 and -26..-1.
static void csiCallback(void *ctx, wifi_csi_info_t *info) {
  if (!info || !info->buf || info->len < 128) return;
  uint8_t ap[6];
  portENTER_CRITICAL(&rbMux); memcpy(ap, apMac, 6); portEXIT_CRITICAL(&rbMux);
  if (memcmp(info->mac, ap, 6) != 0) return;                       // only frames from our access point
  Frame f; f.t = millis(); f.rssi = info->rx_ctrl.rssi;
  const int8_t *b = info->buf;
  for (int g = 0; g < GROUPS; g++) {
    float sum = 0; int cnt = 0;
    for (int j = g * 52 / GROUPS; j < (g + 1) * 52 / GROUPS; j++) {
      int k = (j < 26) ? (1 + j) : (38 + (j - 26));
      float im = b[2 * k], re = b[2 * k + 1];
      sum += sqrtf(re * re + im * im); cnt++;
    }
    f.g[g] = (uint16_t)(cnt ? (sum / cnt) * 100.0f : 0);
  }
  rbPush(f);
  csiCount++;
  // RuView: forward the raw I/Q at most every 20 ms (50 Hz, same cap as RuView's own firmware)
  if (rvEnabled && f.t - rvLastMs >= 20) {
    rvLastMs = f.t;
    portENTER_CRITICAL(&rbMux);
    uint8_t next = (rvHead + 1) % RVQ;
    if (next != rvTail) {
      ruview_capture(&rvq[rvHead], info->buf, info->len, info->rx_ctrl.rssi, info->rx_ctrl.noise_floor,
                     info->rx_ctrl.channel, info->rx_ctrl.cwb, info->rx_ctrl.stbc, info->first_word_invalid);
      rvHead = next;
    } else rvDropped++;
    portEXIT_CRITICAL(&rbMux);
  }
}
#endif

void startCsi() {
  csiActive = false;
#if HAS_CLASSIC_CSI
  if (!S.csi) return;
  uint8_t *b = WiFi.BSSID();
  if (b) memcpy(apMac, b, 6);
  wifi_csi_config_t c;
  memset(&c, 0, sizeof(c));
  c.lltf_en = true; c.htltf_en = true; c.stbc_htltf2_en = true; c.ltf_merge_en = true;
  c.channel_filter_en = false; c.manu_scale = false; c.shift = 0;
  esp_err_t e1 = esp_wifi_set_csi_config(&c);
  esp_err_t e2 = esp_wifi_set_csi_rx_cb(&csiCallback, nullptr);
  esp_err_t e3 = esp_wifi_set_csi(true);
  csiActive = (e1 == ESP_OK && e2 == ESP_OK && e3 == ESP_OK);
  Serial.printf("[csi] %s (%d/%d/%d)\n", csiActive ? "enabled" : "not available -> RSSI mode", e1, e2, e3);
#endif
}

static esp_ping_handle_t pingHandle = nullptr;
void startPing() {
  IPAddress gw = WiFi.gatewayIP();
  esp_ping_config_t pc = ESP_PING_DEFAULT_CONFIG();
  ip_addr_t target;
  IP_ADDR4(&target, gw[0], gw[1], gw[2], gw[3]);
  pc.target_addr = target;
  pc.count = ESP_PING_COUNT_INFINITE;
  pc.interval_ms = 1000 / PING_HZ;
  pc.timeout_ms = 1000;
  pc.data_size = 8;
  pc.task_stack_size = 4096;
  esp_ping_callbacks_t cbs;
  memset(&cbs, 0, sizeof(cbs));
  if (esp_ping_new_session(&pc, &cbs, &pingHandle) == ESP_OK) esp_ping_start(pingHandle);
  else Serial.println("[ping] could not start");
}

// ------------------------------------------------------------------ LD2450 radar
HardwareSerial RadarSerial(1);       // UART1 exists on every ESP32 variant (Serial2 does not on C3/C6)
Target targets[3];
uint32_t radarLastFrame = 0, radarFrames = 0;
bool radarSeen = false;

static int16_t ldDecode(uint8_t lo, uint8_t hi) {
  uint16_t raw = lo | (hi << 8);
  return (raw & 0x8000) ? (int16_t)(raw - 0x8000) : (int16_t)(-(int16_t)raw);
}
void readRadar() {
  if (!S.radar) return;
  static uint8_t buf[30]; static uint8_t n = 0;
  static const uint8_t hdr[4] = {0xAA, 0xFF, 0x03, 0x00};
  int budget = 256;                                     // don't starve the rest of the loop
  while (RadarSerial.available() && budget-- > 0) {
    uint8_t b = (uint8_t)RadarSerial.read();
    if (n < 4) {
      if (b == hdr[n]) buf[n++] = b;
      else if (b == hdr[0]) { buf[0] = b; n = 1; }
      else n = 0;
      continue;
    }
    buf[n++] = b;
    if (n < 30) continue;
    n = 0;
    if (buf[28] != 0x55 || buf[29] != 0xCC) continue;
    for (int i = 0; i < 3; i++) {
      const uint8_t *t = buf + 4 + i * 8;
      bool empty = true;
      for (int k = 0; k < 8; k++) if (t[k]) { empty = false; break; }
      targets[i].valid = !empty;
      if (!empty) { targets[i].x = ldDecode(t[0], t[1]); targets[i].y = ldDecode(t[2], t[3]); targets[i].speed = ldDecode(t[4], t[5]); }
    }
    radarLastFrame = millis(); radarFrames++; radarSeen = true;
  }
}
bool radarLive() { return radarSeen && millis() - radarLastFrame < 1500; }

// ------------------------------------------------------------------ call button
uint32_t btnCount = 0, btnDownSince = 0;
bool btnLatched = false, callPending = false;
uint32_t callSince = 0;
bool sendNow = false;

void readButton(uint32_t now) {
  if (S.btnPin < 0) return;
  bool down = digitalRead(S.btnPin) == LOW;
  if (down) {
    if (!btnDownSince) btnDownSince = now;
    if (!btnLatched && now - btnDownSince > 300) {      // 0.3 s debounce: a deliberate press
      btnLatched = true;
      btnCount++;
      callPending = true; callSince = now;
      ledMode = LED_CALL;
      sendNow = true;                                    // report immediately, don't wait for the batch timer
      beep(80);
      Serial.printf("[button] call #%lu\n", (unsigned long)btnCount);
    }
  } else { btnDownSince = 0; btnLatched = false; }
  if (callPending && now - callSince > 10UL * 60 * 1000) { callPending = false; ledMode = LED_RUN; }  // give up blinking after 10 min
}

// ------------------------------------------------------------------ commands from CareHub (UDP 5601)
IPAddress serverIp;
bool serverKnown = false;

void handleCommands() {
  int len = cmdUdp.parsePacket();
  if (len <= 0) return;
  char b[256];
  int n = cmdUdp.read(b, sizeof(b) - 1);
  if (n <= 0) return;
  b[n] = 0;
  IPAddress from = cmdUdp.remoteIP();
  // accept only from the configured CareHub, and only with the node key when one is set
  if (S.host.length() && serverKnown && !(from == serverIp)) return;
  if (S.key.length()) {
    String want = "\"key\":\"" + S.key + "\"";
    if (!strstr(b, want.c_str())) return;
  }
  if (strstr(b, "\"cmd\":\"ack\"")) {
    callPending = false; ledMode = LED_ACKED; ledUntil = millis() + 60000;
    beep(60); delay(80); beep(60);
    Serial.println("[cmd] call acknowledged by staff");
  } else if (strstr(b, "\"cmd\":\"clear\"")) {
    callPending = false; ledMode = LED_RUN;
  } else if (strstr(b, "\"cmd\":\"identify\"")) {
    ledMode = LED_IDENTIFY; ledUntil = millis() + 15000; beep(150);
  } else if (strstr(b, "\"cmd\":\"reboot\"")) {
    delay(200); ESP.restart();
  }
}

// ------------------------------------------------------------------ web pages
const char CSS[] PROGMEM =
  "<meta name=viewport content='width=device-width,initial-scale=1'><style>body{font-family:-apple-system,sans-serif;max-width:480px;margin:18px auto;padding:0 14px;color:#18212f}"
  "label{display:block;margin:12px 0 4px;font-weight:600;font-size:14px}input,select{width:100%;padding:10px;font-size:16px;box-sizing:border-box;border:1px solid #ccd;border-radius:8px}"
  "button,.b{display:block;margin-top:16px;width:100%;padding:12px;font-size:17px;background:#0f6f8f;color:#fff;border:0;border-radius:8px;text-align:center;text-decoration:none}"
  "fieldset{border:1px solid #dde;border-radius:10px;margin-top:14px}small{color:#667}td{padding:4px 8px}.row{display:flex;gap:8px}.row>div{flex:1}</style>";

String esc(const String &s) {
  String o; o.reserve(s.length() + 8);
  for (char c : s) { if (c == '<') o += "&lt;"; else if (c == '>') o += "&gt;"; else if (c == '&') o += "&amp;"; else if (c == '"') o += "&quot;"; else o += c; }
  return o;
}
String networks;
void scanNetworks() {
  int n = WiFi.scanNetworks();
  networks = "";
  for (int i = 0; i < n && i < 25; i++) {
    String s = WiFi.SSID(i); if (!s.length()) continue;
    networks += "<option value=\"" + esc(s) + "\">" + esc(s) + " (" + String(WiFi.RSSI(i)) + " dBm)</option>";
  }
}
bool authed() {
  if (portalMode || S.admin.isEmpty()) return true;
  if (!web.authenticate("admin", S.admin.c_str())) { web.requestAuthentication(); return false; }
  return true;
}
String pinField(const char *name, const char *label, int8_t v) {
  return "<div><label>" + String(label) + "</label><input name=" + name + " type=number value=" + String(v) + "></div>";
}
void handleConfigPage() {
  if (!authed()) return;
  String p = "<!DOCTYPE html><html><head><title>CareHub node</title>" + String(FPSTR(CSS)) + "</head><body>";
  p += "<h2>CareHub Room Node</h2><small>" + esc(S.node) + " · firmware " FW_VERSION " · " + (HAS_CLASSIC_CSI ? "CSI capable" : "RSSI-only chip") + "</small>";
  p += "<form method=POST action=/save><fieldset><legend>WiFi</legend>";
  p += "<label>Network</label><select onchange=\"document.getElementsByName('ssid')[0].value=this.value\"><option value=''>-- choose --</option>" + networks + "</select>";
  p += "<label>SSID</label><input name=ssid value=\"" + esc(S.ssid) + "\" placeholder='or type a hidden network'>";
  p += "<label>Password</label><input name=pass type=password value=\"" + esc(S.pass) + "\"></fieldset>";
  p += "<fieldset><legend>CareHub</legend><label>Room number *</label><input name=room required value=\"" + esc(S.room) + "\">";
  p += "<label>Node name</label><input name=node value=\"" + esc(S.node) + "\"><small>unique, e.g. room101-a</small>";
  p += "<div class=row><div><label>Server IP</label><input name=host value=\"" + esc(S.host) + "\" placeholder='blank = broadcast'></div>";
  p += "<div><label>UDP port</label><input name=port type=number value=" + String(S.port) + "></div></div>";
  p += "<label>Node key (CAREHUB_NODE_KEY)</label><input name=key value=\"" + esc(S.key) + "\" placeholder='optional, recommended'></fieldset>";
  p += "<fieldset><legend>RuView sensing server (optional)</legend><small>Send raw CSI in RuView's ADR-018 format – lets this ESP32 feed RuView even though RuView's own firmware needs an ESP32-S3.</small>";
  p += "<div class=row><div><label>RuView IP</label><input name=rvh value=\"" + esc(S.rvHost) + "\" placeholder='blank = off'></div>";
  p += "<div><label>UDP port</label><input name=rvp type=number value=" + String(S.rvPort) + "></div>";
  p += "<div><label>Node id</label><input name=rvi type=number min=0 max=255 value=" + String(S.rvId) + "></div></div></fieldset>";
  p += "<fieldset><legend>Features</legend><label><input type=checkbox name=csi style='width:auto' " + String(S.csi ? "checked" : "") + "> WiFi sensing (CSI)</label>";
  p += "<label><input type=checkbox name=radar style='width:auto' " + String(S.radar ? "checked" : "") + "> LD2450 radar (auto-detected)</label>";
  p += "<div class=row>" + pinField("rrx", "Radar RX pin", S.radarRx) + pinField("rtx", "Radar TX pin", S.radarTx) + "</div>";
  p += "<div class=row>" + pinField("btn", "Call button pin (-1 off)", S.btnPin) + pinField("led", "LED pin", S.ledPin) + pinField("buzz", "Buzzer pin (-1 off)", S.buzzPin) + "</div></fieldset>";
  p += "<fieldset><legend>Security</legend><label>Admin password for this page and firmware updates</label><input name=admin type=password value=\"" + esc(S.admin) + "\" placeholder='strongly recommended'></fieldset>";
  p += "<button type=submit>Save & restart</button></form>";
  if (portalMode) p += "<a class=b style='background:#667' href=/rescan>Rescan WiFi networks</a>";
  p += "</body></html>";
  web.send(200, "text/html", p);
}
void handleSave() {
  if (!authed()) return;
  if (web.arg("ssid").length()) S.ssid = web.arg("ssid");
  if (web.hasArg("pass")) S.pass = web.arg("pass");
  S.room = web.arg("room"); S.room.trim();
  if (web.arg("node").length()) { S.node = web.arg("node"); S.node.trim(); }
  S.host = web.arg("host"); S.host.trim();
  S.port = web.arg("port").toInt() > 0 ? web.arg("port").toInt() : 5600;
  S.key = web.arg("key"); S.admin = web.arg("admin");
  S.csi = web.hasArg("csi"); S.radar = web.hasArg("radar");
  S.radarRx = web.arg("rrx").toInt(); S.radarTx = web.arg("rtx").toInt();
  S.btnPin = web.arg("btn").toInt();  S.ledPin = web.arg("led").toInt(); S.buzzPin = web.arg("buzz").toInt();
  S.rvHost = web.arg("rvh"); S.rvHost.trim();
  S.rvPort = web.arg("rvp").toInt() > 0 ? web.arg("rvp").toInt() : 5005;
  long rid = web.arg("rvi").toInt();
  S.rvId = (uint8_t)(rid < 0 ? 0 : rid > 255 ? 255 : rid);
  saveSettings();
  web.send(200, "text/html", String("<html><head>") + FPSTR(CSS) + "</head><body><h2>Saved ✓</h2><p>Restarting and joining <b>" + esc(S.ssid) +
           "</b>. The node appears in CareHub → Admin → ESP32 devices within a minute.</p></body></html>");
  delay(1200); ESP.restart();
}
void handleStatus() {
  String p = "<!DOCTYPE html><html><head><title>CareHub node</title><meta http-equiv=refresh content=5>" + String(FPSTR(CSS)) + "</head><body>";
  p += "<h2>Room " + esc(S.room) + "</h2><table>";
  p += "<tr><td>Node</td><td><b>" + esc(S.node) + "</b> (fw " FW_VERSION ")</td></tr>";
  p += "<tr><td>WiFi</td><td>" + esc(WiFi.SSID()) + ", " + String(WiFi.RSSI()) + " dBm, ch " + String(WiFi.channel()) + "</td></tr>";
  p += "<tr><td>IP</td><td>" + WiFi.localIP().toString() + "</td></tr>";
  p += "<tr><td>Sensing</td><td>" + String(csiActive ? "CSI" : "RSSI only") + " · " + String(csiCount) + " frames</td></tr>";
  String rad = !S.radar ? "off" : (radarLive() ? "LD2450 live" : (radarSeen ? "NO DATA – check wiring" : "not connected"));
  if (radarLive()) { int c = 0; for (auto &t : targets) c += t.valid; rad += ", " + String(c) + " target(s)"; }
  p += "<tr><td>Radar</td><td>" + rad + "</td></tr>";
  p += "<tr><td>Call button</td><td>" + String(S.btnPin < 0 ? "off" : (callPending ? "<b style='color:#c01c28'>CALLING</b>" : "ready")) + " · pressed " + String(btnCount) + "×</td></tr>";
  p += "<tr><td>RuView</td><td>" + (S.rvHost.isEmpty() ? String("off") : (rvEnabled ? esc(S.rvHost) + ":" + String(S.rvPort) + " · id " + String(S.rvId) + " · " + String(rvSent) + " frames" : String("needs CSI – this board/core has none"))) + "</td></tr>";
  p += "<tr><td>Server</td><td>" + (S.host.length() ? esc(S.host) : String("broadcast")) + ":" + String(S.port) + "</td></tr>";
  p += "<tr><td>Uptime</td><td>" + String(millis() / 60000) + " min · heap " + String(ESP.getFreeHeap() / 1024) + " kB</td></tr></table>";
  p += "<a class=b href=/config>Settings</a><a class=b style='background:#445' href=/update>Firmware update</a></body></html>";
  web.send(200, "text/html", p);
}
void handleUpdatePage() {
  if (!authed()) return;
  web.send(200, "text/html", String("<html><head>") + FPSTR(CSS) + "</head><body><h2>Firmware update</h2><p>Current: " FW_VERSION
           "</p><form method=POST action=/update enctype=multipart/form-data><input type=file name=fw accept=.bin required><button>Upload & install</button></form></body></html>");
}
void handleUpdateDone() {
  if (!authed()) return;
  bool ok = !Update.hasError();
  web.send(200, "text/html", ok ? "Update OK – restarting…" : "Update FAILED – the old firmware is still running.");
  delay(800);
  if (ok) ESP.restart();
}
void handleUpdateUpload() {
  if (!portalMode && S.admin.length() && !web.authenticate("admin", S.admin.c_str())) return;
  HTTPUpload &u = web.upload();
  if (u.status == UPLOAD_FILE_START) { Serial.printf("[ota] %s\n", u.filename.c_str()); if (!Update.begin(UPDATE_SIZE_UNKNOWN)) Update.printError(Serial); }
  else if (u.status == UPLOAD_FILE_WRITE) { if (Update.write(u.buf, u.currentSize) != u.currentSize) Update.printError(Serial); }
  else if (u.status == UPLOAD_FILE_END) { if (!Update.end(true)) Update.printError(Serial); }
}
void setupWebRoutes() {
  web.on("/", portalMode ? handleConfigPage : handleStatus);
  web.on("/config", HTTP_GET, handleConfigPage);
  web.on("/save", HTTP_POST, handleSave);
  web.on("/update", HTTP_GET, handleUpdatePage);
  web.on("/update", HTTP_POST, handleUpdateDone, handleUpdateUpload);
  web.on("/rescan", []() { scanNetworks(); web.sendHeader("Location", "/"); web.send(302, "text/plain", ""); });
  if (portalMode) web.onNotFound([]() { web.sendHeader("Location", "http://192.168.4.1/"); web.send(302, "text/plain", ""); });
  web.begin();
}

void runPortal(uint32_t timeoutMs) {
  portalMode = true;
  ledMode = LED_SETUP;
  WiFi.disconnect(true);
  WiFi.mode(WIFI_AP_STA);
  scanNetworks();
  uint8_t m[6]; WiFi.macAddress(m);
  char ap[32]; snprintf(ap, sizeof(ap), "CareHub-Setup-%02X%02X", m[4], m[5]);
  WiFi.softAP(ap, SETUP_AP_PASS);
  dns.start(53, "*", WiFi.softAPIP());
  setupWebRoutes();
  Serial.printf("[setup] hotspot %s / %s -> http://192.168.4.1\n", ap, SETUP_AP_PASS);
  uint32_t start = millis();
  while (timeoutMs == 0 || millis() - start < timeoutMs) {
    dns.processNextRequest(); web.handleClient(); updateLed(millis()); delay(2);
  }
  ESP.restart();
}

// ------------------------------------------------------------------ main
void setup() {
  Serial.begin(115200);
  pinMode(BOOT_PIN, INPUT_PULLUP);
  WiFi.mode(WIFI_STA);
  loadSettings();
  if (S.ledPin >= 0) pinMode(S.ledPin, OUTPUT);
  if (S.buzzPin >= 0) { pinMode(S.buzzPin, OUTPUT); digitalWrite(S.buzzPin, LOW); }
  if (S.btnPin >= 0) pinMode(S.btnPin, INPUT_PULLUP);
  Serial.printf("\nCareHub Room Node %s · node %s · room %s\n", FW_VERSION, S.node.c_str(), S.room.c_str());

  uint32_t t0 = millis(); bool held = true;
  while (millis() - t0 < 2000) { if (digitalRead(BOOT_PIN) == HIGH) { held = false; break; } delay(20); }
  prefs.begin("carehub", false); bool want = prefs.getBool("portal", false); if (want) prefs.putBool("portal", false); prefs.end();
  if (held || want || S.ssid.isEmpty() || S.room.isEmpty()) runPortal(0);

  WiFi.setHostname(S.node.c_str());
  WiFi.begin(S.ssid.c_str(), S.pass.c_str());
  uint32_t st = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - st < 45000) { updateLed(millis()); delay(50); }
  if (WiFi.status() != WL_CONNECTED) { Serial.println("[wifi] failed – setup hotspot for 5 min"); runPortal(5UL * 60 * 1000); }
  WiFi.setSleep(false);                                     // power save drops most CSI frames
  WiFi.setAutoReconnect(true);
  Serial.printf("[wifi] %s ip %s gw %s\n", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(), WiFi.gatewayIP().toString().c_str());

  if (S.host.length() && serverIp.fromString(S.host)) serverKnown = true;
  if (S.radar) RadarSerial.begin(256000, SERIAL_8N1, S.radarRx, S.radarTx);
  startCsi();
  if (csiActive && S.rvHost.length() && rvIp.fromString(S.rvHost)) {
    rvEnabled = true;
    Serial.printf("[ruview] sending ADR-018 frames to %s:%u as node %u\n", S.rvHost.c_str(), S.rvPort, S.rvId);
  } else if (S.rvHost.length()) Serial.println("[ruview] needs CSI (not available on this board/core) or a valid IP");
  startPing();
  udp.begin(0);
  cmdUdp.begin(CMD_PORT);
  if (MDNS.begin(S.node.c_str())) MDNS.addService("http", "tcp", 80);
  web.on("/reconfigure", HTTP_POST, []() {
    if (!authed()) return;
    prefs.begin("carehub", false); prefs.putBool("portal", true); prefs.end();
    web.send(200, "text/plain", "Restarting into setup mode"); delay(400); ESP.restart();
  });
  setupWebRoutes();
  ledMode = LED_RUN;
}

static char pkt[4096];
uint32_t lastSend = 0, lastRssi = 0, lastWifiOk = 0, lastBssid = 0, lastStat = 0;

void loop() {
  uint32_t now = millis();
  web.handleClient();
  handleCommands();
  readRadar();
  readButton(now);
  updateLed(now);

  if (WiFi.status() == WL_CONNECTED) {
    lastWifiOk = now;
    if (now - lastBssid > 5000) {                          // follow roaming between access points
      lastBssid = now;
      uint8_t *b = WiFi.BSSID();
      if (b) { portENTER_CRITICAL(&rbMux); memcpy(apMac, b, 6); portEXIT_CRITICAL(&rbMux); }
    }
  } else if (now - lastWifiOk > 120000) ESP.restart();

  if (!csiActive && now - lastRssi >= 1000 / PING_HZ && WiFi.status() == WL_CONNECTED) {
    lastRssi = now;
    Frame f; memset(&f, 0, sizeof(f)); f.t = now; f.rssi = WiFi.RSSI(); rbPush(f);
  }

  // RuView frames go out as soon as they arrive (not batched)
  if (rvEnabled && WiFi.status() == WL_CONNECTED) {
    static uint8_t rvbuf[RUVIEW_HDR + RUVIEW_MAX_IQ];
    for (int k = 0; k < 4; k++) {
      bool have = false; uint16_t len = 0;
      portENTER_CRITICAL(&rbMux);
      if (rvTail != rvHead) { len = ruview_serialize(&rvq[rvTail], S.rvId, rvSeq, rvbuf); rvTail = (rvTail + 1) % RVQ; have = true; }
      portEXIT_CRITICAL(&rbMux);
      if (!have) break;
      udp.beginPacket(rvIp, S.rvPort); udp.write(rvbuf, len); udp.endPacket();
      rvSeq++; rvSent++;
    }
  }

  if ((now - lastSend < SEND_MS && !sendNow) || WiFi.status() != WL_CONNECTED) { delay(1); return; }
  lastSend = now; sendNow = false;

  int n = snprintf(pkt, sizeof(pkt),
                   "{\"v\":2,\"node\":\"%s\",\"room\":\"%s\",\"mode\":\"%s\",\"fw\":\"%s\",\"mac\":\"%s\",\"btn\":%lu,\"calling\":%s",
                   S.node.c_str(), S.room.c_str(), csiActive ? "csi" : "rssi", FW_VERSION, WiFi.macAddress().c_str(),
                   (unsigned long)btnCount, callPending ? "true" : "false");
  if (S.key.length()) n += snprintf(pkt + n, sizeof(pkt) - n, ",\"key\":\"%s\"", S.key.c_str());
  if (radarLive()) {
    n += snprintf(pkt + n, sizeof(pkt) - n, ",\"r\":[");
    bool first = true;
    for (auto &t : targets) if (t.valid) { n += snprintf(pkt + n, sizeof(pkt) - n, "%s[%d,%d,%d]", first ? "" : ",", t.x, t.y, t.speed); first = false; }
    n += snprintf(pkt + n, sizeof(pkt) - n, "]");
  } else if (S.radar && radarSeen) {
    n += snprintf(pkt + n, sizeof(pkt) - n, ",\"radar_fault\":true");
  }
  if (now - lastStat > 10000) {
    lastStat = now;
    n += snprintf(pkt + n, sizeof(pkt) - n, ",\"stat\":{\"up\":%lu,\"heap\":%lu,\"rssi\":%d,\"ip\":\"%s\",\"feat\":\"%s%s%s\"}",
                  (unsigned long)(now / 1000), (unsigned long)ESP.getFreeHeap(), (int)WiFi.RSSI(), WiFi.localIP().toString().c_str(),
                  csiActive ? "csi " : "rssi ", radarSeen ? "radar " : "", S.btnPin >= 0 ? "button" : "");
  }
  n += snprintf(pkt + n, sizeof(pkt) - n, ",\"f\":[");
  bool first = true;
  Frame f;
  while (n < (int)sizeof(pkt) - 120 && rbPop(f)) {
    n += snprintf(pkt + n, sizeof(pkt) - n, "%s[%lu,%d", first ? "" : ",", (unsigned long)f.t, f.rssi);
    if (csiActive) for (int g = 0; g < GROUPS; g++) n += snprintf(pkt + n, sizeof(pkt) - n, ",%u", f.g[g]);
    n += snprintf(pkt + n, sizeof(pkt) - n, "]");
    first = false;
  }
  n += snprintf(pkt + n, sizeof(pkt) - n, "]}");

  IPAddress dst = serverKnown ? serverIp : IPAddress(255, 255, 255, 255);
  udp.beginPacket(dst, S.port);
  udp.write((const uint8_t *)pkt, n);
  udp.endPacket();
}
