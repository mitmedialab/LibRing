# SY01 ring (PixArt PAR2860) — notes

Source: a GitHub issue in @yuxiangcheng2002's private repo (2026-12-04)
and the RWFit 6.2.8 Android app (decompiled with jadx 1.5.7).

## Hardware (from the issue)
- MCU **PixArt PAR2860** (Cortex-M0), no public SDK.
- Accel **SC7A20H**, PPG **HX3918** (same as SR08).
- Stock firmware 2.5.0 (ours), 2.5.9 on the vendor server.
- Flash: dual bank A/B, `0x31000` bank stride, ~11 KB free per bank.

## Our ring
- `30:33:00:00:20:F3`, name `SY01`.
- Adv services `A00A` (RWFit protocol) + `180D`.
- Manufacturer data (company 0x06D6):
  `02 00 81 00 | 52 30 33 00 00 20 F3 | 80 | "CD30330000"`.
- Linux/bleak: connects but sees **0 services** (same as SR16:
  the ring drops slow centrals; see the SR16 att.c route).

## Firmware server
- `GET https://www.ruiwo168.com/api/device/getOtaUpgradeInfo`
  `?currentVersion=<ver>&deviceId=<MAC>&model=<deviceModel>&platform=1&appversion=6.2.8`
- Reply `FirmwareInfoBean`: deviceModel, downloadUrl, fromVersion, toVersion, size, summary.
- App code: `e8/f3.java` (RingOtaService), `com/example/network/api/DeviceApi.java`.
- `model` = deviceClazz string the ring reports (FIRMWARE_VERSION reply), `currentVersion` = its deviceNo string.
- `member/getModelInfo?model=30330200` → known model, note "PR07V22_SY01",
  image `cdn.ruiwo168.com/model/30330200/...png`.
- `getOtaUpgradeInfo` with model 30330200 + our MAC + guessed versions → `data: null`.
  Don't guess more (friend's notes: don't brute-force the API).
  Clean route: bind the ring in RWFit on the rooted phone, open the update page,
  capture the `downloadUrl` (logcat "查询OTA" / snoop / proxy).
- @yuxiangcheng2002's private repo (readable by us),
  `ble-re/rwfit/` (rwfit_proto.py, flasher.py, ota_probe.py, OTA.md) and
  `docs/rwfit-*.md`. The 2.5.9 patcher is not pushed yet (main only, last push 2026-11-23).

## Stock firmware (got it 2026-12-04)
- **Our ring is another variant than the friend's**:
  ours model `30330000`, fw **2.1.1**, board `PR07V21_SY01`;
  friend's model `30330200`, fw 2.5.0/2.5.9, `PR07V22_SY01`.
- RWFit's own query (from its log on the phone, `files/logger/network/`):
  `getOtaUpgradeInfo?currentVersion=2.1.1&deviceId=30:33:00:00:20:F3&model=30330000&platform=1&appversion=6.2.8`
- Reply: toVersion **2.1.4**, fromVersion 0.0.0, size 174952,
  `http://cdn.ruiwo168.com/ota/30330000/kMqaCa_PR07V21_SY01_30330000_V2.1.4_HBAT_20250807_22263213.bin`
- Saved: `stock_fw/PR07V21_SY01_30330000_V2.1.4_HBAT_20250807.bin` (git-ignored),
  sha256 8fb5ee37...fa531e50, byte sum16 0x8E8E.
- Plain unencrypted Cortex-M image: vector table at 0, SP 0x20007688,
  reset 0x100000D5 → **load address 0x10000000**.
- Note: 2.1.1 on our ring is NOT saved anywhere: OTA to 2.1.4 would be one-way.

## OTA platform detection (b7/f0.java)
After service discovery the app picks the OTA platform by service:
- `FF00` service + `FF01` char → **PXI** (PixArt) ← SY01
- `00010203-0405-0607-0809-0a0b0c0d1912` → Telink
- others: ZK, Nordic.

## PixArt OTA protocol (d7/b.java, j7/i.java)
- Everything goes to **char FF01**: commands AND data.
- Write **with response**. Notifications on FF01 enabled.
- Replies: notify on FF01, or a **read** of FF01 (app reads 1 s after INIT).
- All integers little-endian.

| Code | Name |
|---|---|
| 0x0E | EVT_COMMAND_COMPLETE (reply) |
| 0x10 | FW_INIT |
| 0x11 | FW_SET_ADDRESS |
| 0x16 | FW_ERASE |
| 0x17 | FW_WRITE (reply after each PRN batch) |
| 0x18 | FW_UPGRADE |
| 0x19 | FW_SECTOR_ERASE |
| 0x20 | FW_WRITE_SET |
| 0x21 | FW_CONNECTION_UPDATE |
| 0x22 | FW_MCU_RESET |
| 0x24 | FW_GET_ATT_MTU |
| 0x25 | FW_OBJECT_CREATE |
| 0x26 | FW_EXECUTE |
| 0x27 | FW_OTA_INIT_NEW |

Flow:
1. `27 | size u32` (OTA_INIT_NEW).
2. Ring replies `0E ?? 27 ?? ?? | a u16 | b u16 | max_object_size u32 | mtu_size u16 | prn u16`
   (bytes 5-8 unknown, 9-12 object size, 13-14 chunk size, 15-16 PRN).
3. `25 | offset u32 | max_object_size u32` (OBJECT_CREATE).
4. Ring replies `25 ...` → send up to `prn` raw data chunks of `mtu_size` bytes
   (never crossing the object end), each a plain write to FF01.
5. Ring replies `17 | sum u16` = running **byte sum mod 0x10000** of all data sent.
   Mismatch → app aborts (error 13).
   - Object full → next OBJECT_CREATE at the new offset.
   - Else → next PRN batch.
6. All sent → `18 | size u32 | sum u16` (UPGRADE).
7. Ring replies `18` → app sends `22 00` (MCU_RESET).
- Checksum = 16-bit byte sum over the whole image. **No signature.**
- App timeout: 15 s per write.

## Next steps
- Try the stage 3 image with the web apps (multi-ring, ppg) and a finger; share the port with the friend.

## Static analysis of stock 2.1.4 (2026-12-04)
- `re/ota_flash.md`: OTA receiver, banks, flasher rules, invariants.
- `re/sensors_timers.md`: I2C buses, SC7A20H, HX3918, soft timers, main loop, watchdog, battery.
- `re/ble_gatt.md`: GATT tables + recipe to add a service, notify API, write dispatch, advertising, pairing.
- Tools: Ghidra 12.2 headless + portable JDK 25 in the session scratchpad (re-download if gone);
  `../shared/pixart/tools/ota.py` (check / scan / services / info / flash).

## Live tests (2026-12-04)
- Linux: BlueZ/bleak connects but finds 0 services, then the ring drops the link at ~2 s
  (right after connect the ring probes the central for ANCS with Find By Type Value, 5 times).
  Fix: raw ATT socket `../shared/pixart/tools/att` (from the SR16 att.c, + "R handle" read and "M mtu");
  fixed handles: FF01 0x36 / CCCD 0x37, B002 0x3E, B003 0x40 / CCCD 0x41. No pairing needed.
- `ota.py info`: before 2.1.1 sum16 0x34AE, tag bytes 02 3E 02 3F 02 (garbage: RWFit sends a 7-byte UPGRADE).
- **Round trip OK**: 2.1.1 → stock 2.1.4 (147 s, MTU 185 → chunk 100, PRN 1), then 2.1.4 → 2.1.4 again (156 s).
  After each: tag "2.1.4", sum16 0x8E8E; RWFit FIRMWARE_VERSION (516) reply `02 01 04 | 0030 0040 | "30330000"`.
- UPGRADE must be 17 bytes: `18 size:u32 sum16 version[10]` (5 non-NUL chars + 5 NUL), from the friend's pxi_flash.py.
- Friend's patcher (patch03b for 30330200 / 2.5.9) is on their main: ble-re/rwfit/ (sy01_patch03b.c,
  build_sy01_patch03b.py, sy01_verify_03b.py Unicorn checks, pxi_flash.py). Their bank map on 30330200:
  banks at 0x1E000 / 0x4F000 (stride 0x31000), base patch below 0x2F000, sensor code in sector 47 (≤ 0x30000).

## LibRing patch for 2.1.4 (2026-12-04, `patch/`)
- Port of the friend's patch03b; address map 2.5.9 → 2.1.4 from function matching (Ghidra
  exports, 710/1105 functions matched) + manual checks of every hook site and literal.
- 2.1.4 differences: main-loop hook at 0x1001ADD0 (bl 0x1000D4D8); read reply is
  FUN_1001D5B4; accel idle counter at 0x200023F0[0x0A] (2.5.9: [0x0B]); no 0x0BC0 service
  (LibRing at handle 0x42: CTRL 0x44, ACC 0x46/0x47, BTN 0x49/0x4A, BATT 0x4C/0x4D, PPG 0x4F/0x50);
  no RWFit "A0" hook: diagnostics on the Control Point (write A0 op arg, then read).
- Stages 1 (service + name + battery + diag), 2 (+ accel), 3 (+ PPG): 0x2BD48..0x2BF20,
  below 0x2F000. All verify.py gates pass (Unicorn, real stock code paths) + mutation test.
- **Stage 1 LIVE OK** on 30:33:00:00:20:F3 (flash 155 s): adv `LibRing_SY01_0F3`; raw discovery
  shows the 128-bit LibRing service + 5 chars; ping OK (HX3918 0x27); battery 338 (~4342 mV) 100 %;
  60 s connected, 29/29 pings. Then stock 2.1.4 re-flashed OK (154 s, tag 2.1.4, sum 0x8E8E).
- **Bank map read live** (A0 01): descriptor 0x200005ED, boot record 0x40, bank A 0x1E000,
  bank B 0x4F000 (stride 0x31000, same as 30330200), settings 0x1000, table 0x500.
  Running from bank B: GATT pointer 0x7844C = 0x4F000 + 0x2944C.
- **Stage 2 LIVE OK**: first version only 43.9 Hz with drops: 2.1.4 sends at most one notification
  per connection event (22.5 ms with BlueZ). Fix in the patch: up to 4 accel samples per main-loop
  pass + request 7.5-10 ms interval while streaming (FUN_1001D31C, like the stock OTA), 30-50 ms after.
  Then 49.6 samples/s, 0 drops in 30 s (x ~2070 at rest = 1 g, range code 3). Patched -> patched OTA OK.
- **Stage 3 LIVE OK** (no finger): accel 50.6/s + PPG 10.2 packets/s together, 50 PPG samples/s
  (HR mode, 2 phases), no sequence gaps; register write 0x28=0x20 + LED select read back with
  FE 26 06; sensor released after unsubscribe. Stock re-flashed after each stage (86-154 s).
- **Worn, web apps (2026-12-04, stage 3 left on the ring)**:
  - Green LED **noisy below current ~16**: sample-to-sample noise 5 % of the reading at current 2,
    0.1 % from 16 (sweep: 16 us pulses cur 16 -> 79k, noise 65; 32 us cur 16 -> 161k, noise 114;
    64 us cur 2 -> 32k, noise 4500). 64 us saturates from current ~14. No even/odd alternation
    (that was the noise). Stock HX3918 setup read back: 0x16 0f, 0x17 ff, 0x1c-1f 40 20 40 20, 0x3d 83.
  - shared/apps/ppg: on `LibRing_SY01*` manual current 16 + 32 us pulses, and the app's own heart rate
    (the patch has no on-ring HR/AGC). Laptop Chrome 60-68 bpm, Android Chrome 63-71 bpm.
  - Android Chrome 158 (Note10+): accel 50.2/s + PPG 48.8 samples/s together (7.5-10 ms accepted).
    The phone had the ring **bonded as HID ("SY01 (Hogp)")** from stock/RWFit: it auto-connected
    and hid the ring from the chooser. Unpaired it in Settings.
  - Laptop Chrome (BlueZ): **intermittent**, 6/s accel on 2 runs, 50.5/s on the next; raw ATT tool
    48.8/s. Guess: the ring's one-time interval request collides with the host's own link setup
    and is lost (no btmon without root to check). Fix idea: re-request while samples pile up.
- **Self-correcting interval** (user's choice, flashed 2026-12-04, stage 3, sum16 0xcbf9, no stock
  round trip): after 50 dropped accel samples the ring asks again, alternating 7.5-10 ms and
  15-30 ms (Apple-safe). Diag page 12 = [conn_fast, drops since request, queue, drops, overruns].
  Laptop Chrome x4: 50.4, 43.1, 42.2, 49.7/s; the two slow runs sat at ~40/s, then jumped to
  50/s after ~7 s (the 15-30 ms re-request). Android x2: 50.8, 50.4/s + PPG 49 samples/s.
  CONN_RETRY_DROPS could go down to ~25 for a faster fix (risk: extra requests at stream start).
- Not tested yet: macOS/Windows.
