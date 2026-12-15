#pragma once
#include "IPAddress.h"
enum { WL_CONNECTED = 3 }; enum { WIFI_STA = 1, WIFI_AP_STA = 3 }; enum { WIFI_AUTH_OPEN = 0 };
struct WiFiClass { void mode(int); bool begin(const char *, const char *); int status(); IPAddress localIP(); IPAddress gatewayIP(); IPAddress softAPIP();
  uint8_t *BSSID(uint8_t *b = nullptr); void macAddress(uint8_t *); String macAddress(); String SSID(); String SSID(int); int32_t RSSI(); int32_t RSSI(int);
  int32_t channel(); int scanNetworks(); int encryptionType(int); bool disconnect(bool = false); bool softAP(const char *, const char *); bool setSleep(bool);
  bool setAutoReconnect(bool); bool setHostname(const char *); };
extern WiFiClass WiFi;
