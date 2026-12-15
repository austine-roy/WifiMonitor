/*
  CareHub ESP32 room sensor  –  works with ANY ESP32 on an ORDINARY WiFi network
  ------------------------------------------------------------------------------
  Boards : ESP32 (WROOM/WROVER), ESP32-S3, ESP32-C3  -> full CSI mode
           ESP32-C6 / others                          -> RSSI-only mode (presence + movement)
  Core   : Arduino-ESP32 2.0.x or 3.x  (Boards Manager: "esp32 by Espressif Systems")
  Libs   : none beyond the core (WiFi, WebServer, DNSServer, Preferences)

  What it does
   1. Joins the care home's normal WiFi router (WPA/WPA2/WPA3-personal).
   2. Pings the router ~20x per second so the router keeps sending frames.
   3. Captures Channel State Information (CSI) of the router's frames. A person's
      breathing, heartbeat and movement subtly change how WiFi propagates in the room.
   4. Streams compact features over UDP to CareHub (port 5600), which computes
      presence, movement, falls, breathing and (experimental) heart rate.

  First-time setup (no programming needed per room)
   * Power the board. If it has no WiFi saved it opens a hotspot "CareHub-Setup-XXXX"
     (password: carehub123). Join it with a phone; the setup page opens automatically
     (or browse to http://192.168.4.1).
   * Pick the WiFi network, type its password, the room number and (optionally) the
     CareHub server IP. Leave the IP blank to auto-broadcast on the local network.
   * To change settings later: hold the BOOT button while powering on (2 s), or
     browse to the sensor's IP address and press "Reconfigure".

  Placement: mount 1–1.5 m high, on the wall opposite or beside the bed, 2–5 m from
  the router/AP line of sight across the bed works best. One sensor per room.
*/

#include <WiFi.h>
#include <WiFiUdp.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#include "esp_wifi.h"
#include "ping/ping_sock.h"
#include "lwip/ip_addr.h"

// ---------------- optional factory defaults (for mass flashing) ----------------
#define DEFAULT_SSID     ""          // e.g. "SunriseCare-Staff"
#define DEFAULT_PASS     ""
#define DEFAULT_HOST     ""          // CareHub server IP; "" = broadcast on the LAN
#define DEFAULT_PORT     5600
#define SETUP_AP_PASS    "carehub123"
#define FW_VERSION       "1.0"
#define PING_HZ          20          // frames requested per second
#define SEND_MS          500         // UDP batch interval
#if defined(CONFIG_IDF_TARGET_ESP32C3) || defined(CONFIG_IDF_TARGET_ESP32C6)
#define BOOT_PIN         9
#else
#define BOOT_PIN         0
#endif
#ifndef LED_BUILTIN
#define LED_BUILTIN      2
#endif

#if defined(CONFIG_IDF_TARGET_ESP32) || defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32C3) || defined(CONFIG_IDF_TARGET_ESP32S2)
#define HAS_CLASSIC_CSI 1
#else
#define HAS_CLASSIC_CSI 0
#endif

Preferences prefs;
WebServer web(80);
DNSServer dns;
WiFiUDP udp;

struct Settings { String ssid, pass, host, room, node; uint16_t port; } S;

// ---------------- CSI ring buffer (filled in WiFi task, drained in loop) ----------------
#define GROUPS 8
struct Frame { uint32_t t; int8_t rssi; uint16_t g[GROUPS]; };
#define RB_SIZE 256
static Frame rb[RB_SIZE];
static volatile uint16_t rbHead = 0, rbTail = 0;
static portMUX_TYPE rbMux = portMUX_INITIALIZER_UNLOCKED;
static uint8_t apMac[6] = {0};
static bool csiActive = false;
static volatile uint32_t csiCount = 0;
static esp_ping_handle_t pingHandle = nullptr;

static inline void rbPush(const Frame &f) {
  portENTER_CRITICAL(&rbMux);
  uint16_t next = (rbHead + 1) % RB_SIZE;
  if (next == rbTail) rbTail = (rbTail + 1) % RB_SIZE;   // overwrite oldest
  rb[rbHead] = f; rbHead = next;
  portEXIT_CRITICAL(&rbMux);
}

#if HAS_CLASSIC_CSI
// LLTF section: 64 subcarriers ordered [0..31, -32..-1], 2 bytes each (imag, real).
// Data subcarriers: +1..+26 -> idx 1..26, -26..-1 -> idx 38..63  (52 total).
static void csiCallback(void *ctx, wifi_csi_info_t *info) {
  if (!info || !info->buf || info->len < 128) return;
  if (memcmp(info->mac, apMac, 6) != 0) return;           // only frames from our router
  Frame f;
  f.t = millis();
  f.rssi = info->rx_ctrl.rssi;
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
}
#endif

// ---------------- settings ----------------
void loadSettings() {
  prefs.begin("carehub", true);
  S.ssid = prefs.getString("ssid", DEFAULT_SSID);
  S.pass = prefs.getString("pass", DEFAULT_PASS);
  S.host = prefs.getString("host", DEFAULT_HOST);
  S.port = prefs.getUShort("port", DEFAULT_PORT);
  S.room = prefs.getString("room", "");
  S.node = prefs.getString("node", "");
  prefs.end();
  if (S.node.length() == 0) {
    uint8_t m[6]; WiFi.macAddress(m);
    char buf[24]; snprintf(buf, sizeof(buf), "esp32-%02x%02x%02x", m[3], m[4], m[5]);
    S.node = buf;
  }
}

void saveSettings() {
  prefs.begin("carehub", false);
  prefs.putString("ssid", S.ssid); prefs.putString("pass", S.pass);
  prefs.putString("host", S.host); prefs.putUShort("port", S.port);
  prefs.putString("room", S.room); prefs.putString("node", S.node);
  prefs.end();
}

String htmlEscape(const String &s) {
  String o; o.reserve(s.length() + 8);
  for (char c : s) {
    if (c == '<') o += "&lt;"; else if (c == '>') o += "&gt;"; else if (c == '&') o += "&amp;";
    else if (c == '"') o += "&quot;"; else o += c;
  }
  return o;
}

// ---------------- setup portal (SoftAP + captive page) ----------------
String networksHtml;

void scanNetworks() {
  int n = WiFi.scanNetworks();
  networksHtml = "";
  for (int i = 0; i < n && i < 25; i++) {
    String ss = WiFi.SSID(i);
    if (ss.length() == 0) continue;
    networksHtml += "<option value=\"" + htmlEscape(ss) + "\">" + htmlEscape(ss) + " (" + String(WiFi.RSSI(i)) + " dBm" +
                    (WiFi.encryptionType(i) == WIFI_AUTH_OPEN ? ", open" : "") + ")</option>";
  }
}

const char PAGE_HEAD[] PROGMEM =
  "<!DOCTYPE html><html><head><meta name=viewport content='width=device-width,initial-scale=1'>"
  "<title>CareHub sensor setup</title><style>body{font-family:sans-serif;max-width:440px;margin:20px auto;padding:0 14px;color:#18212f}"
  "label{display:block;margin:12px 0 4px;font-weight:600;font-size:14px}input,select{width:100%;padding:10px;font-size:16px;box-sizing:border-box;border:1px solid #ccd;border-radius:8px}"
  "button{margin-top:18px;width:100%;padding:12px;font-size:17px;background:#0f6f8f;color:#fff;border:0;border-radius:8px}small{color:#667}</style></head><body>";

void handleSetupPage() {
  String p = FPSTR(PAGE_HEAD);
  p += "<h2>CareHub room sensor</h2><p><small>Node " + htmlEscape(S.node) + " · firmware " FW_VERSION " · " +
       (HAS_CLASSIC_CSI ? "CSI capable" : "RSSI-only board") + "</small></p><form method=POST action=/save>";
  p += "<label>WiFi network</label><select name=ssid_sel onchange=\"document.getElementsByName('ssid')[0].value=this.value\">"
       "<option value=''>-- choose --</option>" + networksHtml + "</select>";
  p += "<label>Network name (SSID)</label><input name=ssid value=\"" + htmlEscape(S.ssid) + "\" placeholder='or type a hidden network'>";
  p += "<label>WiFi password</label><input name=pass type=password value=\"" + htmlEscape(S.pass) + "\">";
  p += "<label>Room number</label><input name=room required value=\"" + htmlEscape(S.room) + "\" placeholder='e.g. 101'>";
  p += "<label>Sensor name</label><input name=node value=\"" + htmlEscape(S.node) + "\"><small>Unique per board, e.g. room101-a</small>";
  p += "<label>CareHub server IP</label><input name=host value=\"" + htmlEscape(S.host) + "\" placeholder='blank = auto (broadcast)'>";
  p += "<label>CareHub UDP port</label><input name=port type=number value=\"" + String(S.port) + "\">";
  p += "<button type=submit>Save & connect</button></form><p><a href=/rescan>Rescan networks</a></p></body></html>";
  web.send(200, "text/html", p);
}

void handleSave() {
  if (web.arg("ssid").length()) S.ssid = web.arg("ssid");
  S.pass = web.arg("pass");
  S.room = web.arg("room"); S.room.trim();
  if (web.arg("node").length()) { S.node = web.arg("node"); S.node.trim(); }
  S.host = web.arg("host"); S.host.trim();
  S.port = web.arg("port").toInt() > 0 ? web.arg("port").toInt() : DEFAULT_PORT;
  saveSettings();
  web.send(200, "text/html", String(FPSTR(PAGE_HEAD)) + "<h2>Saved ✓</h2><p>The sensor is restarting and will join <b>" +
           htmlEscape(S.ssid) + "</b>. It appears in CareHub → Admin → Devices within a minute.</p></body></html>");
  delay(1500);
  ESP.restart();
}

void runSetupPortal(uint32_t timeoutMs) {
  WiFi.disconnect(true);
  WiFi.mode(WIFI_AP_STA);
  scanNetworks();
  uint8_t m[6]; WiFi.macAddress(m);
  char apName[32]; snprintf(apName, sizeof(apName), "CareHub-Setup-%02X%02X", m[4], m[5]);
  WiFi.softAP(apName, SETUP_AP_PASS);
  dns.start(53, "*", WiFi.softAPIP());
  web.on("/", handleSetupPage);
  web.on("/save", HTTP_POST, handleSave);
  web.on("/rescan", []() { scanNetworks(); web.sendHeader("Location", "/"); web.send(302); });
  web.onNotFound([]() { web.sendHeader("Location", "http://192.168.4.1/"); web.send(302); });   // captive portal
  web.begin();
  Serial.printf("[setup] hotspot %s (pass %s) -> http://192.168.4.1\n", apName, SETUP_AP_PASS);
  uint32_t start = millis();
  while (timeoutMs == 0 || millis() - start < timeoutMs) {
    dns.processNextRequest();
    web.handleClient();
    digitalWrite(LED_BUILTIN, (millis() / 150) % 2);       // fast blink = setup mode
    delay(2);
  }
  ESP.restart();
}

// ---------------- status page in normal operation ----------------
void handleStatus() {
  String p = FPSTR(PAGE_HEAD);
  p += "<h2>CareHub sensor – room " + htmlEscape(S.room) + "</h2><p>Node <b>" + htmlEscape(S.node) + "</b><br>WiFi " +
       htmlEscape(WiFi.SSID()) + " (" + String(WiFi.RSSI()) + " dBm, ch " + String(WiFi.channel()) + ")<br>IP " +
       WiFi.localIP().toString() + "<br>Mode: " + (csiActive ? "CSI" : "RSSI-only") + "<br>CSI frames: " + String(csiCount) +
       "<br>Server: " + (S.host.length() ? htmlEscape(S.host) : String("broadcast")) + ":" + String(S.port) +
       "<br>Uptime: " + String(millis() / 60000) + " min</p>"
       "<form method=POST action=/reconfigure><button>Reconfigure (opens setup hotspot)</button></form></body></html>";
  web.send(200, "text/html", p);
}

// ---------------- traffic generator: ping the gateway ----------------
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
  esp_ping_callbacks_t cbs = {};
  if (esp_ping_new_session(&pc, &cbs, &pingHandle) == ESP_OK) esp_ping_start(pingHandle);
  else Serial.println("[ping] could not start; CSI rate will depend on normal traffic");
}

bool connectWiFi(uint32_t timeoutMs) {
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(S.node.c_str());
  WiFi.begin(S.ssid.c_str(), S.pass.c_str());
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < timeoutMs) {
    digitalWrite(LED_BUILTIN, (millis() / 500) % 2);
    delay(100);
  }
  return WiFi.status() == WL_CONNECTED;
}

void startCsi() {
#if HAS_CLASSIC_CSI
  memcpy(apMac, WiFi.BSSID(), 6);
  wifi_csi_config_t c;
  memset(&c, 0, sizeof(c));
  c.lltf_en = true; c.htltf_en = true; c.stbc_htltf2_en = true; c.ltf_merge_en = true;
  c.channel_filter_en = false; c.manu_scale = false; c.shift = 0;
  esp_err_t e1 = esp_wifi_set_csi_config(&c);
  esp_err_t e2 = esp_wifi_set_csi_rx_cb(&csiCallback, nullptr);
  esp_err_t e3 = esp_wifi_set_csi(true);
  csiActive = (e1 == ESP_OK && e2 == ESP_OK && e3 == ESP_OK);
  Serial.printf("[csi] %s (%d %d %d)\n", csiActive ? "enabled" : "NOT available – using RSSI mode", e1, e2, e3);
#else
  csiActive = false;
  Serial.println("[csi] this chip uses RSSI-only mode");
#endif
}

// ---------------- main ----------------
void setup() {
  Serial.begin(115200);
  pinMode(LED_BUILTIN, OUTPUT);
  pinMode(BOOT_PIN, INPUT_PULLUP);
  WiFi.mode(WIFI_STA);
  loadSettings();
  Serial.printf("\nCareHub sensor %s, node %s, room %s\n", FW_VERSION, S.node.c_str(), S.room.c_str());

  // hold BOOT for 2 s at power-on -> setup portal
  uint32_t t0 = millis(); bool held = true;
  while (millis() - t0 < 2000) { if (digitalRead(BOOT_PIN) == HIGH) { held = false; break; } delay(20); }
  if (held || S.ssid.length() == 0 || S.room.length() == 0) runSetupPortal(0);

  if (!connectWiFi(45000)) {
    Serial.println("[wifi] could not connect – opening setup portal for 5 minutes");
    runSetupPortal(5 * 60 * 1000);
  }
  WiFi.setSleep(false);                 // power-save would drop most CSI frames
  WiFi.setAutoReconnect(true);
  Serial.printf("[wifi] connected to %s, ip %s, gw %s\n", WiFi.SSID().c_str(),
                WiFi.localIP().toString().c_str(), WiFi.gatewayIP().toString().c_str());
  startCsi();
  startPing();
  udp.begin(0);
  web.on("/", handleStatus);
  web.on("/reconfigure", HTTP_POST, []() {
    web.send(200, "text/html", "Restarting into setup mode… join the CareHub-Setup hotspot.");
    delay(500);
    prefs.begin("carehub", false); prefs.putBool("portal", true); prefs.end();
    ESP.restart();
  });
  web.begin();
}

char pkt[4096];
uint32_t lastSend = 0, lastRssi = 0, lastWifiOk = 0;

void loop() {
  web.handleClient();
  uint32_t now = millis();

  // one-shot portal request from the status page
  static bool checkedPortal = false;
  if (!checkedPortal) {
    checkedPortal = true;
    prefs.begin("carehub", false);
    bool p = prefs.getBool("portal", false);
    if (p) prefs.putBool("portal", false);
    prefs.end();
    if (p) runSetupPortal(10 * 60 * 1000);
  }

  if (WiFi.status() == WL_CONNECTED) {
    lastWifiOk = now;
    // follow roaming between access points (multi-AP buildings): CSI is filtered by the current AP
    static uint32_t lastBssidCheck = 0;
    if (now - lastBssidCheck > 5000) {
      lastBssidCheck = now;
      uint8_t *b = WiFi.BSSID();
      if (b && memcmp(b, apMac, 6) != 0) {
        portENTER_CRITICAL(&rbMux); memcpy(apMac, b, 6); portEXIT_CRITICAL(&rbMux);
        Serial.println("[wifi] access point changed, following new BSSID");
      }
    }
  }
  else if (now - lastWifiOk > 120000) ESP.restart();       // stuck offline for 2 min

  // RSSI-only mode: sample the link RSSI at PING_HZ
  if (!csiActive && now - lastRssi >= 1000 / PING_HZ && WiFi.status() == WL_CONNECTED) {
    lastRssi = now;
    Frame f; memset(&f, 0, sizeof(f)); f.t = now; f.rssi = WiFi.RSSI();
    rbPush(f);
  }

  if (now - lastSend >= SEND_MS && WiFi.status() == WL_CONNECTED) {
    lastSend = now;
    int n = snprintf(pkt, sizeof(pkt),
                     "{\"v\":1,\"node\":\"%s\",\"room\":\"%s\",\"mode\":\"%s\",\"fw\":\"%s\",\"mac\":\"%s\",\"f\":[",
                     S.node.c_str(), S.room.c_str(), csiActive ? "csi" : "rssi", FW_VERSION, WiFi.macAddress().c_str());
    bool first = true;
    while (n < (int)sizeof(pkt) - 120) {
      Frame f;
      portENTER_CRITICAL(&rbMux);
      bool empty = (rbTail == rbHead);
      if (!empty) { f = rb[rbTail]; rbTail = (rbTail + 1) % RB_SIZE; }
      portEXIT_CRITICAL(&rbMux);
      if (empty) break;
      n += snprintf(pkt + n, sizeof(pkt) - n, "%s[%lu,%d", first ? "" : ",", (unsigned long)f.t, f.rssi);
      if (csiActive) for (int g = 0; g < GROUPS; g++) n += snprintf(pkt + n, sizeof(pkt) - n, ",%u", f.g[g]);
      n += snprintf(pkt + n, sizeof(pkt) - n, "]");
      first = false;
    }
    n += snprintf(pkt + n, sizeof(pkt) - n, "]}");
    IPAddress dst;
    if (S.host.length() == 0 || !dst.fromString(S.host)) dst = IPAddress(255, 255, 255, 255);
    udp.beginPacket(dst, S.port);
    udp.write((const uint8_t *)pkt, n);
    udp.endPacket();
    digitalWrite(LED_BUILTIN, LOW);
  }
  if (now % 3000 < 30) digitalWrite(LED_BUILTIN, HIGH);    // short blink every 3 s = running
  delay(2);
}
