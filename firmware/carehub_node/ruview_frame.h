// RuView ADR-018 CSI frame serializer – lets any ESP32 (including the classic ESP32 that RuView's own firmware
// doesn't target) feed a RuView sensing server.
//
// Layout (RuView firmware/esp32-csi-node/README.md, ADR-018; all multi-byte fields little-endian):
//   [0..3]   magic 0xC5110001          [4] node id (0-255)       [5] antenna count
//   [6..7]   subcarrier count (u16)     [8..11] frequency MHz (u32) [12..15] sequence (u32)
//   [16]     RSSI (i8)                  [17] noise floor (i8)       [18] PPDU type (0 = untagged)
//   [19]     flags: bit0 40 MHz, bit2 STBC, bit5 invalid first CSI word zeroed by firmware
//   [20..]   I/Q: n_antennas × n_subcarriers × 2 bytes – the raw ESP-IDF CSI buffer, exactly as RuView's
//            ESP32-S3 firmware forwards it (int8 pairs, imaginary first, per ESP-IDF's wifi_csi_info_t.buf)
//
// Header-only and free of Arduino types so it can be unit-tested on a PC (firmware/test/ruview_frame_test.cpp).
#pragma once
#include <stdint.h>
#include <string.h>

#define RUVIEW_MAGIC        0xC5110001u
#define RUVIEW_HDR          20
#define RUVIEW_MAX_IQ       384          // LLTF + HT-LTF + STBC HT-LTF = 3 × 64 subcarriers × 2 bytes
#define RUVIEW_FLAG_40MHZ   0x01
#define RUVIEW_FLAG_STBC    0x04
#define RUVIEW_FLAG_ZEROED  0x20

struct RuviewRaw {                        // one captured CSI frame waiting to be sent
  uint16_t len;                           // bytes of I/Q in data
  int8_t   rssi;
  int8_t   noise;
  uint8_t  channel;
  uint8_t  flags;
  uint8_t  data[RUVIEW_MAX_IQ];
};

static inline uint32_t ruview_freq_mhz(uint8_t ch) {
  if (ch >= 1 && ch <= 13) return 2407u + 5u * ch;   // 2.4 GHz band
  if (ch == 14) return 2484u;
  if (ch >= 32) return 5000u + 5u * ch;               // 5 GHz (ESP32-C5 etc.)
  return 0;
}

static inline void ruview_put32(uint8_t *p, uint32_t v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }

// Fill a RuviewRaw from the driver's buffer. first_word_invalid: ESP-IDF flag – the first 4 bytes are garbage on
// some chips; RuView's firmware zeroes them and sets flag bit5, so do the same.
static inline void ruview_capture(RuviewRaw *r, const int8_t *buf, uint16_t len, int8_t rssi, int8_t noise,
                                  uint8_t channel, bool cwb40, bool stbc, bool first_word_invalid) {
  if (len > RUVIEW_MAX_IQ) len = RUVIEW_MAX_IQ;
  len &= ~1u;                                          // whole I/Q pairs only
  memcpy(r->data, buf, len);
  r->len = len; r->rssi = rssi; r->noise = noise; r->channel = channel; r->flags = 0;
  if (cwb40) r->flags |= RUVIEW_FLAG_40MHZ;
  if (stbc) r->flags |= RUVIEW_FLAG_STBC;
  if (first_word_invalid && len >= 4) { memset(r->data, 0, 4); r->flags |= RUVIEW_FLAG_ZEROED; }
}

// Serialize to out (must hold RUVIEW_HDR + RUVIEW_MAX_IQ). Returns the frame length.
static inline uint16_t ruview_serialize(const RuviewRaw *r, uint8_t node_id, uint32_t seq, uint8_t *out) {
  const uint8_t n_ant = 1;                             // every ESP32 variant reports CSI for one antenna
  const uint16_t n_sub = r->len / 2 / n_ant;
  ruview_put32(out + 0, RUVIEW_MAGIC);
  out[4] = node_id;
  out[5] = n_ant;
  out[6] = (uint8_t)(n_sub & 0xFF); out[7] = (uint8_t)(n_sub >> 8);
  ruview_put32(out + 8, ruview_freq_mhz(r->channel));
  ruview_put32(out + 12, seq);
  out[16] = (uint8_t)r->rssi;
  out[17] = (uint8_t)r->noise;
  out[18] = 0;                                         // PPDU type: untagged
  out[19] = r->flags;
  memcpy(out + RUVIEW_HDR, r->data, r->len);
  return (uint16_t)(RUVIEW_HDR + r->len);
}
