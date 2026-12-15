#pragma once
#include "Arduino.h"
struct Preferences { bool begin(const char *, bool); void end(); String getString(const char *, const String &); size_t putString(const char *, const String &);
  uint16_t getUShort(const char *, uint16_t); size_t putUShort(const char *, uint16_t); bool getBool(const char *, bool); size_t putBool(const char *, bool);
  int8_t getChar(const char *, int8_t); size_t putChar(const char *, int8_t); uint8_t getUChar(const char *, uint8_t); size_t putUChar(const char *, uint8_t); };
