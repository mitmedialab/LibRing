# PixArt rings: shared code (SR16, SY01)

The SR16 and the SY01 use the same chip (PixArt PAR2860) and the same vendor firmware family
(RWFit). LibRing patches the stock image: the code below is shared, each ring folder keeps only
what differs (stock addresses, hook sites, GATT layout, features).

| File | What |
|---|---|
| `pixart.mk` | make rules included by `SR16/Makefile` and `SY01/Makefile`: build, flash (with retries), flash-stock, scan, info, diag, battery |
| `patch/core.c` | the patch code (C). A ring's patch file (`SR16/patch/sr16_patch255.c`, `SY01/patch/sy01_patch214.c`) sets the stock addresses and the features (`HAS_TOUCH`, `HAS_APP`, ...: see the top of core.c), then includes it |
| `patch/patchlib.py` | the builder: GATT tables, clang + link, hook sites, report. A ring's `patch/build.py` holds its configuration and calls it |
| `patch/emu.py` | the emulator checks (Unicorn runs the real patched image). A ring's `patch/verify.py` holds its stock addresses and may add gates (SR16: display, button) |
| `tools/ota.py` | PixArt OTA flasher (FF00/FF01): check, scan, info, flash |
| `tools/libring.py` | LibRing service tests over BLE (diag, battery, acc, ppg, time, app...), `--model SR16/SY01` |
| `tools/att.c` | raw LE ATT client used by both tools (BlueZ's GATT client drops these rings); `make att` builds it |

Features are enabled per ring: the SY01 is the older port (stages 1-3, 200 ms accel timer, 128-bit
UUID in the scan response); the SR16 has the newer ones (20 ms accel timer, touch button, connection
gate, bulk read, stage 4 app). To bring an SR16 feature to the SY01: set its flag in
`SY01/patch/sy01_patch214.c` (with the SY01 addresses it needs), and the matching hooks in
`SY01/patch/build.py` and checks in `SY01/patch/verify.py`.

Safety: `build.py` writes an image only if every emulator gate passes. An untested image can still
lock a ring out (SWD needed): flash a new image on one ring first.
