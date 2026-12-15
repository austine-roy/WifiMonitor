#pragma once
#include "Arduino.h"
struct IPAddress { IPAddress() {} IPAddress(uint8_t, uint8_t, uint8_t, uint8_t) {} uint8_t operator[](int) const { return 0; }
  bool fromString(const char *); bool fromString(const String &); String toString() const; bool operator==(const IPAddress &) const; };
