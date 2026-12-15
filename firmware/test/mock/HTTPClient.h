#pragma once
#include "Arduino.h"
struct HTTPClient { void setTimeout(uint16_t); bool begin(const String &); void addHeader(const String &, const String &); int POST(const String &); String getString(); void end(); };
