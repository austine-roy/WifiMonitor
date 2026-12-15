#pragma once
#include <cstdint>
typedef struct { union { struct { uint32_t addr; } ip4; } u_addr; uint8_t type; } ip_addr_t;
#define IP_ADDR4(ipaddr, a, b, c, d) do { (ipaddr)->u_addr.ip4.addr = ((uint32_t)(a)) | ((uint32_t)(b) << 8) | ((uint32_t)(c) << 16) | ((uint32_t)(d) << 24); (ipaddr)->type = 0; } while (0)
