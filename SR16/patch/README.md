# SR16 LibRing patch (stock 2.5.5, SY14V10)

Port of `../../SY01/patch/` (SY01 2.1.4) to the SR16 stock image `30380000 2.5.5`
(`../stock_fw/`, not in git). Addresses: `../re/address_map.md`, `../tools/fwmatch.py`,
`../tools/verify_map.py`.

- Name `LibRing_SR16_XXX` (XXX = low 12 bits of the BLE address: `LibRing_SR16_7A2`).
- GATT = the 2.5.9 table: GAP, GATT, PixArt OTA FF00 (0x34-0x3B), RWFit A00A (0x3C-0x41),
  vendor 0x0BC0 (0x42-0x47, kept), **LibRing at 0x48** (CTRL 0x4A, ACC 0x4C, BTN 0x4F,
  BATT 0x52, PPG 0x55). HID removed (no pairing).
- Diagnostics ping answers `'S' '6'`. The LED display stays with the stock code.

## Build

```sh
~/miniconda/envs/sy01-patch/bin/python build.py --stage 1   # -> build/sr16_libring_255_s1.bin
```

The code shared with the SY01 is in `../../shared/pixart/` (`patch/core.c`, `patchlib.py`, `emu.py`); here
only the SR16 configuration (`sr16_patch255.c`: addresses, features and the stage 4 app;
`build.py`; `verify.py` + the display and button gates). `make` in `SR16/` builds stage 4.

Stage 1 (2026-12-08): all Unicorn gates PASS (static, gatt, boot_adv, hooks_abi, acc, ppg,
gatt_rw, ota_path, mutations). Image ends 0x2ED90 (624 B below 0x2F000).

Live 2026-12-08: stage 1 flashed on 38:00:00:00:B7:A2 (LibRing_SR16_7A2), round trip to stock OK,
ring left on stage 1. Details: ../NOTES.md.

**SR16 scan response max 26 B** (stock struct at 0x2000207C): ours is the 11 B manufacturer
data only, no 128-bit UUID. 29 B broke the button (fixed 2026-12-08, user-tested).

## Stages

| Stage | Adds | Status |
|---|---|---|
| 1 | LibRing service, name, battery, diagnostics | live OK |
| 2 | 50 Hz accelerometer (20 ms timer), touch button notify, stock slow-interval gate; camera-test helpers: simulated touch `A1`, RAM peek `A0 02..17`, charger test mode | live OK |
| 3 | PPG (HX3918) | live OK, on the ring; ends 0x2F0C8 (PPG code in sector 47, see below) |

Size limits: always-on code + constants below **0x2F000**, the whole image up to **0x30000** (friend's
layout; banks are 0x31000 apart). verify.py gate `sector47` checks that nothing at >= 0x2F000 runs on the
always-on paths. Flash stage 3 with `../../shared/pixart/tools/ota.py flash ... --ver 2.5.5 --max-size 0x30000`.

Camera tests: `../tools/README_ringcam.md`.

Debug variants (output name gets a suffix): `--skip-hook adv` (stock advertising),
`--adv-passthru` (stock data, counted), `--no-ram-name` (RAM name left alone).

## Flash and test (ask first: a crashing image needs SWD)

```sh
cd ..                             # SR16/ (RING=38:00:00:00:B7:A2 by default)
make info                         # read-only: OTA boot record
make flash-stock                  # back to the vendor firmware
make flash STAGE=1                # build + verify + flash a stage (4 also starts the app)
make diag                         # LibRing diagnostics (../shared/pixart/tools/libring.py)
make battery
```
