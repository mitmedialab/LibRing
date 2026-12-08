# SY01 LibRing patch (stock 2.1.4, PR07V21)

Binary patch of the stock RWFit firmware `30330000 2.1.4` (in `../stock_fw/`, not in git).
Port of the 2.5.9 "patch03b" from [@yuxiangcheng2002](https://github.com/yuxiangcheng2002)'s
private repo (`ble-re/rwfit/`), every address re-resolved for 2.1.4 (see `../re/`).

- Name `LibRing_SY01_XXX` (XXX = low 12 bits of the BLE address).
- LibRing GATT service (same UUIDs as the SR08 firmware), HID removed (no pairing).
- Scan response: same manufacturer data as the SR08 (commit, flags, battery, %).
- PixArt OTA (FF00/FF01) and the RWFit service (A00A) unchanged.

## Stages (one feature at a time)

| Stage | Adds | Hooks |
|---|---|---|
| 1 | LibRing service, name, battery read, diagnostics | boot, adv, GATT read/write, CCCD, disconnect |
| 2 | 50 Hz accelerometer stream | + main loop, accel timer, accel FIFO tap |
| 3 | PPG (HX3918, raw 4-phase) | + HX3918 I2C gates, PPG tick gate |

Connection interval (stage 2+): the 2.1.4 stack sends one notification per connection event,
so while streaming the ring asks for 7.5-10 ms. If the host refuses it (Apple: min >= 15 ms)
or loses it, accel samples get dropped: after 50 drops (`CONN_RETRY_DROPS`) the ring asks
again, alternating 7.5-10 ms and Apple-safe 15-30 ms. Back to 30-50 ms when streaming stops.
State: diag page 12 (`A0 01 0C`).

## Build

```sh
conda create -n sy01-patch -c conda-forge clang=21 python=3.12 pip   # once
~/miniconda/envs/sy01-patch/bin/pip install unicorn==2.1.4 capstone==5.0.7
~/miniconda/envs/sy01-patch/bin/python build.py --stage 1   # -> build/sy01_libring_214_s1.bin
```

`build.py` writes the image only if every `verify.py` gate passes (Unicorn runs the real
patched image: GATT parse, boot/advertising, hook ABI, streams, OTA path, mutation test).

## Flash and test (ask first: a crashing image needs SWD)

```sh
cd ../tools
python3 sy01_ota.py flash ../patch/build/sy01_libring_214_s1.bin ADDR --yes --ver 2.1.4
python3 sy01_libring.py diag ADDR      # ping + flash map (bank addresses)
python3 sy01_libring.py battery ADDR
python3 sy01_ota.py flash ../stock_fw/PR07V21_SY01_30330000_V2.1.4_HBAT_20250807.bin ADDR --yes --ver 2.1.4
```

Always test the way back to stock right after a new stage.
