// Minimal host-side stand-ins for the Arduino-ESP32 API, used ONLY to syntax/type-check the sketches with g++.
#pragma once
#include <cstdint>
#include <cstring>
#include <cstdio>
#include <cmath>
#include <string>
#include <functional>
#define PROGMEM
#define IRAM_ATTR
#define HIGH 1
#define LOW 0
#define INPUT_PULLUP 2
#define OUTPUT 1
#define SERIAL_8N1 0x800001c
#define CONFIG_IDF_TARGET_ESP32 1
class __FlashStringHelper;
#define FPSTR(p) (reinterpret_cast<const __FlashStringHelper *>(p))
class String {
 public:
  std::string s;
  String() {}
  String(const char *c) : s(c ? c : "") {}
  String(const std::string &x) : s(x) {}
  String(const __FlashStringHelper *f) : s(reinterpret_cast<const char *>(f)) {}
  String(char c) : s(1, c) {}
  String(int v) : s(std::to_string(v)) {}
  String(unsigned v) : s(std::to_string(v)) {}
  String(long v) : s(std::to_string(v)) {}
  String(unsigned long v) : s(std::to_string(v)) {}
  String(float v) : s(std::to_string(v)) {}
  unsigned length() const { return s.size(); }
  bool isEmpty() const { return s.empty(); }
  const char *c_str() const { return s.c_str(); }
  void trim() {}
  void reserve(unsigned) {}
  long toInt() const { return atol(s.c_str()); }
  bool operator==(const String &o) const { return s == o.s; }
  bool operator!=(const String &o) const { return s != o.s; }
  String &operator+=(const String &o) { s += o.s; return *this; }
  String &operator+=(const char *o) { s += o; return *this; }
  String &operator+=(char c) { s += c; return *this; }
  String &operator+=(int v) { s += std::to_string(v); return *this; }
  char operator[](unsigned i) const { return s[i]; }
  const char *begin() const { return s.data(); }
  const char *end() const { return s.data() + s.size(); }
};
inline String operator+(const String &a, const String &b) { return String(a.s + b.s); }
inline String operator+(const String &a, const char *b) { return String(a.s + b); }
inline String operator+(const char *a, const String &b) { return String(std::string(a) + b.s); }
inline String operator+(const String &a, char b) { return String(a.s + b); }
inline String operator+(const String &a, int b) { return String(a.s + std::to_string(b)); }
inline String operator+(const String &a, const __FlashStringHelper *b) { return a + String(b); }
template <class T> T constrain(T v, T lo, T hi) { return v < lo ? lo : v > hi ? hi : v; }
unsigned long millis(); void delay(unsigned long); int digitalRead(int); void digitalWrite(int, int); void pinMode(int, int);
struct Print { size_t printf(const char *, ...); size_t println(const char *); void begin(unsigned long); };
struct HardwareSerial : Print { HardwareSerial(int) {} void begin(unsigned long, uint32_t, int8_t, int8_t); int available(); int read(); };
extern Print Serial;
struct EspClass { void restart(); uint32_t getFreeHeap(); };
extern EspClass ESP;
typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(m) (void)(m)
#define portEXIT_CRITICAL(m) (void)(m)
#define portENTER_CRITICAL_ISR(m) (void)(m)
#define portEXIT_CRITICAL_ISR(m) (void)(m)
