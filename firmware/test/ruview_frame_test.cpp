// Builds ADR-018 frames with the firmware's serializer and writes them to stdout for ruview_frame_test.py.
#include <cstdio>
#include "../carehub_node/ruview_frame.h"
int main() {
  int8_t buf[384];
  for (int i = 0; i < 384; i++) buf[i] = (int8_t)((i * 7) % 120 - 60);
  RuviewRaw r; uint8_t out[RUVIEW_HDR + RUVIEW_MAX_IQ];
  ruview_capture(&r, buf, 384, -52, -93, 6, false, true, true);       // classic ESP32: LLTF+HT-LTF+STBC, ch 6
  uint16_t n = ruview_serialize(&r, 7, 4242, out);
  fwrite(&n, 2, 1, stdout); fwrite(out, 1, n, stdout);
  ruview_capture(&r, buf, 128, -60, -95, 11, true, false, false);     // LLTF only, 40 MHz, ch 11
  n = ruview_serialize(&r, 255, 1, out);
  fwrite(&n, 2, 1, stdout); fwrite(out, 1, n, stdout);
  return 0;
}
