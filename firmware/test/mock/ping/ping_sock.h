#pragma once
#include "../esp_wifi.h"
#include "../lwip/ip_addr.h"
typedef void *esp_ping_handle_t;
#define ESP_PING_COUNT_INFINITE (0)
typedef struct { uint32_t count, interval_ms, timeout_ms, data_size; int tos; int ttl; ip_addr_t target_addr; uint32_t task_stack_size, task_prio; uint32_t interface; } esp_ping_config_t;
#define ESP_PING_DEFAULT_CONFIG() { 5, 1000, 1000, 64, 0, 64, {}, 2048, 2, 0 }
typedef struct { void *cb_args; void (*on_ping_success)(esp_ping_handle_t, void *); void (*on_ping_timeout)(esp_ping_handle_t, void *); void (*on_ping_end)(esp_ping_handle_t, void *); } esp_ping_callbacks_t;
esp_err_t esp_ping_new_session(const esp_ping_config_t *, const esp_ping_callbacks_t *, esp_ping_handle_t *); esp_err_t esp_ping_start(esp_ping_handle_t);
