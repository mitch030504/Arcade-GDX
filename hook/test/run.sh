#!/bin/sh
# Host tests of the pure parts of the hook (no Windows, no game, no wheel).
#   sh hook/test/run.sh
set -e
cd "$(dirname "$0")/.."
CC=${CC:-cc}
OUT=${OUT:-out/test}
mkdir -p "$OUT"

$CC -O2 -Wall -Wextra -o "$OUT/ffb_map_test" src/ffb_map.c test/ffb_map_test.c
$CC -O2 -Wall -Wextra -o "$OUT/ffb_logic_test" src/ffb_logic.c test/ffb_logic_test.c
$CC -O2 -Wall -Wextra -o "$OUT/input_map_test" src/input_map.c test/input_map_test.c -lm
$CC -O2 -Wall -Wextra -o "$OUT/input_schedule_test" src/input_map.c test/input_schedule_test.c
$CC -O2 -Wall -Wextra -o "$OUT/switch_snapshot_test" src/input_map.c test/switch_snapshot_test.c
$CC -O2 -Wall -Wextra -I src -o "$OUT/divlen_test" test/divlen_test.c
$CC -O2 -Wall -Wextra -o "$OUT/camera_transform_test" src/camera_transform.c test/camera_transform_test.c
$CC -O2 -Wall -Wextra -I src -o "$OUT/video_res_test" src/video_res.c test/video_res_test.c
$CC -O2 -Wall -Wextra -I src -o "$OUT/highres_test" src/highres_logic.c test/highres_test.c -lm
$CC -O2 -Wall -Wextra -o "$OUT/qr_test" src/qr.c test/qr_fixture.c test/qr_test.c -lm
$CC -O2 -Wall -Wextra -o "$OUT/analog_cal_test" src/analog_cal.c test/analog_cal_test.c
$CC -O2 -Wall -Wextra -o "$OUT/boot_seq_test" src/boot_seq.c test/boot_seq_test.c
$CC -O2 -Wall -Wextra -I src -o "$OUT/boot_probe_test" src/boot_probe_logic.c test/boot_probe_test.c
$CC -O2 -Wall -Wextra -I src -o "$OUT/card_phys_test" src/card_phys.c src/card_block.c test/card_phys_test.c
$CC -O2 -Wall -Wextra -I src -o "$OUT/dinput_vtbl_test" src/dinput_vtbl.c test/dinput_vtbl_test.c

"$OUT/ffb_map_test"
"$OUT/ffb_logic_test"
"$OUT/input_map_test"
"$OUT/input_schedule_test"
"$OUT/switch_snapshot_test"
"$OUT/divlen_test"
"$OUT/camera_transform_test"
"$OUT/video_res_test"
"$OUT/highres_test"
"$OUT/qr_test"
"$OUT/analog_cal_test"
"$OUT/boot_seq_test"
"$OUT/boot_probe_test"
"$OUT/card_phys_test"
"$OUT/dinput_vtbl_test"
echo "hook/test: all host tests passed"
