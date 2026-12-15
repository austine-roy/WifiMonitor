#pragma once
#include <cstdint>
typedef int esp_err_t;
#define ESP_OK 0
typedef struct { signed rssi : 8; unsigned cwb : 1; unsigned stbc : 2; signed noise_floor : 8; unsigned channel : 4; } wifi_pkt_rx_ctrl_t;
typedef struct { wifi_pkt_rx_ctrl_t rx_ctrl; uint8_t mac[6]; uint8_t dmac[6]; bool first_word_invalid; int8_t *buf; uint16_t len; } wifi_csi_info_t;
typedef struct { bool lltf_en, htltf_en, stbc_htltf2_en, ltf_merge_en, channel_filter_en, manu_scale; uint8_t shift; } wifi_csi_config_t;
typedef void (*wifi_csi_cb_t)(void *ctx, wifi_csi_info_t *data);
esp_err_t esp_wifi_set_csi_config(const wifi_csi_config_t *); esp_err_t esp_wifi_set_csi_rx_cb(wifi_csi_cb_t, void *); esp_err_t esp_wifi_set_csi(bool);
