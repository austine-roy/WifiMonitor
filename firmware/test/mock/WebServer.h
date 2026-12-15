#pragma once
#include "Arduino.h"
enum HTTPMethod { HTTP_ANY, HTTP_GET, HTTP_POST }; enum { UPLOAD_FILE_START, UPLOAD_FILE_WRITE, UPLOAD_FILE_END };
struct HTTPUpload { int status; String filename; uint8_t buf[1]; size_t currentSize; };
struct WebServer { WebServer(int) {} typedef std::function<void(void)> THandlerFunction;
  void on(const char *, THandlerFunction); void on(const char *, HTTPMethod, THandlerFunction); void on(const char *, HTTPMethod, THandlerFunction, THandlerFunction);
  void onNotFound(THandlerFunction); void begin(); void handleClient(); void send(int, const char * = nullptr, const String & = String(""));
  void send(int, const char *, const char *); void sendHeader(const String &, const String &, bool = false); String arg(const char *); bool hasArg(const char *);
  bool authenticate(const char *, const char *); void requestAuthentication(); HTTPUpload &upload(); };
