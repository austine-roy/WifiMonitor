#pragma once
#include "IPAddress.h"
struct DNSServer { bool start(uint16_t, const String &, const IPAddress &); void processNextRequest(); };
