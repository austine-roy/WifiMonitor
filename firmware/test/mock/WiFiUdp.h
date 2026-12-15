#pragma once
#include "IPAddress.h"
struct WiFiUDP { uint8_t begin(uint16_t); int beginPacket(IPAddress, uint16_t); size_t write(const uint8_t *, size_t); int endPacket(); int parsePacket(); int read(char *, size_t); IPAddress remoteIP(); };
