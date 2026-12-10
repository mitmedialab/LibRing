# SR16 ring — can we do what we did on the SY01?

First look 2026-12-08, **without the ring** (it was off): everything below comes from the
2026-12-01 SpO2 recordings (`recordings/2026-12-01_spo2_vs_sr16/`), the RWFit app notes
(`../SY01/NOTES.md`) and @yuxiangcheng2002's private repo.

## What we know
- Address `38:00:00:00:B7:A2`, adv name `SR16`, app RWFit (`com.rw.revivalfit`).
- Services (bluetoothctl, 2026-12-01): `180D`, `A00A`, `0BC0`, ...
- **Same RWFit firmware family as the SY01**:
  - Same ATT handles: B002 write `0x3E`, B003 notify `0x40` / CCCD `0x41`.
  - RWFit also enables CCCD **`0x37`** on the SR16. On the SY01, `0x37` is the CCCD of
    **FF01 = the PixArt OTA characteristic**.
  - FIRMWARE_VERSION (516) reply has the SY01 layout and length (0x13):
    `02 04 10 | 02 05 00 | 00 30 00 40 00 | "303....."` → firmware **2.5.0**,
    model string starts with `303` (rest lost: MTU 23 cut every capture at 20 bytes).
  - Has the `0BC0` service, like the friend's SY01 `30330200` (2.5.x, also shipped with 2.5.0).
    Our SY01 `30330000` (2.1.x) has none.
- So the SR16 is **very likely a PixArt PAR2860** ring with the **2.5.x** code base.

## 1. OTA: probably yes (same as SY01)
- RWFit picks the OTA type from the services: `FF00` + `FF01` → PixArt ("PXI").
- If the SR16 has `FF00`/`FF01` (CCCD 0x37 says yes), the SY01 flasher should work as is:
  `../shared/pixart/tools/ota.py` (raw ATT socket, FF01 `0x36`, no pairing, no signature,
  16-bit byte-sum checksum, dual bank A/B).
- **To confirm (read-only, ring on the charger, phone BT off):**
  1. `python3 ../shared/pixart/tools/ota.py info 38:00:00:00:B7:A2` (raw ATT, FF01 handle 0x36)
     → a `0E .. 23` reply = PixArt OTA receiver; gives version tag + sum16 of the running
     image (writes no flash). (`ota.py services` uses bleak: sees 0 services here.)
  2. Read the full FIRMWARE_VERSION reply with a bigger MTU → exact model (8 chars).
  - The SR16 needed a bond for the A00A commands on 2026-12-01 (see memory/recording);
    FF01 on the SY01 needed none.

## Model (from the phone, 2026-12-08)
- RWFit MMKV store (`files/mmkv/mmkv.default`, key `38:00:00:00:B7:A2device_model_info`):
  model **`30380000`**, note "SY14V10_乐也_SR16（中性软件）" → board **SY14V10**.
- RWFit's network logs from 2026-12-01 are gone (only 12-04 and 12-08 kept).

## Vendor server: no image for this model
- `getOtaUpgradeInfo?currentVersion=2.5.0&deviceId=38:00:00:00:B7:A2&model=30380000...` → `data: null`.
- Same with `currentVersion=1.0.0` → `data: null`. So no SR16 image on the server
  (at least not for this ring). Stopped there (no guessing).
- The APK bundles no ring firmware (only watch-face `dial_base_*.bin`).
- The PixArt OTA receiver has **no flash read command** (SDK `ota.h`: 0x10-0x24, writes only).

## STOCK FIRMWARE FOUND (2026-12-08): 2.5.5
- Official RWFitSDK docs (RW_Android_SDK `doc/blesdkandroid_en.md` 3.2.3.1, same in iOS/Flutter/
  HarmonyOS/RN docs) give the list endpoint:
  `GET https://ruiwo168.com/api/device/getOtaListByModel?model=30380000`
  → id 289, fromVersion 0.0.0, **toVersion 2.5.5**, size 187096, created 2026-07-27,
  `http://cdn.ruiwo168.com/2026-07-27/unclassified/2081631289299951616.bin`
  (`getOtaUpgradeInfo` returned null for this ring: that one is per-device / staged).
- Saved: `stock_fw/SR16_30380000_V2.5.5.bin` (git-ignored), sha256 08debc19...498453b7, sum16 **0x7536**.
- Plain Cortex-M0 image: SP 0x20007DB8, reset 0x100000D5 → load **0x10000000**.
  Strings: `30380000` @0x671C (model, like `30330200` @0x6960 in 2.5.9), `SR16` @0xD53C,
  GATT default name `PixArt BLE Keyboard` @0x2B2CE (2.5.9: @0x2C693).
  → same 2.5.x code base as the friend's SY01 30330200 2.5.9 (SP 0x20007DB0, 189356 B).
- Our ring runs **2.5.0** (not saved anywhere): the first flash is one-way to 2.5.5 at best.
- RWFitSDK repos + 4 forks: no firmware file in any git history (checked 2026-12-08).
- The official docs say: model must match `deviceClazz` exactly, or the ring may be bricked.

## Online search (2026-12-08): no SR16 image anywhere
- github.com/jupitercore-max/sr16-ble-debug (Web Bluetooth page for an SR16): lists services
  `FF00` (FF01/FF02/FF03), `0BC0` (0BC1/0BC2), `A00A`, `180D` → **independent confirmation
  of the PixArt OTA service on an SR16**.
- github.com/TheInsidiousMachine/smart-ring-repacker: SY01 30330000 2.1.4 only (same as ours),
  no SR16, no dump route; says no SWD recovery shown.
- PulseLoop (saksham2001/PulseLoopiOS) supports SR16 over the A00A protocol; "JieLi framing"
  there is only the vendor SDK's name for the AB frames, not the chip.
- Another SR16 runs fw V2.3.1 (openclaw-attention-ring, repo now gone): SR16 builds exist
  on several versions, but none is public.

## 2. Stock firmware binary: not yet (old plan below)
- Needed to decompile: the binary patch is tied to exact addresses of one stock image.
- Vendor server: `getOtaUpgradeInfo?currentVersion=2.5.0&deviceId=38:00:00:00:B7:A2&model=<model>&platform=1&appversion=6.2.8`
  → `downloadUrl` on `cdn.ruiwo168.com/ota/<model>/...bin`.
- Missing piece: the **exact model** (`303xxxxx`). Don't guess it on the server.
- Ways to get it:
  - **Phone (best)**: RWFit's own log `files/logger/network/` may already hold the SR16 OTA
    query from 2026-12-01 (it held the SY01 one). Needs the rooted Note10+ on USB.
  - **Ring**: version reply with MTU > 23, or the "CD<model>" manufacturer data in its adv.

## 3. LibRing_SR16_XXX: plan once we have the binary
- Name rule (stash + SY01 patch): `LibRing_<MODEL>_XXX`, XXX = low 12 bits of the address
  → this ring = **`LibRing_SR16_7A2`** (16 chars, same slot as `LibRing_SY01_0F3`).
- Base: the friend's **2.5.9 patches** (patch03b..03d, `ble-re/rwfit/`), closer than our
  2.1.4 port: same 2.5.x code base, `0BC0` service present.
- Steps (same as SY01):
  1. Ghidra on the stock image (load 0x10000000), find the function matches with 2.5.9.
  2. Re-resolve every hook + literal (`SY01/patch/build.py` + `verify.py` style, Unicorn gates).
  3. Stage 1 only: name + LibRing service + battery + diag. Flash only with the user's OK,
     then **round trip back to stock** before stage 2 (accel) and 3 (PPG).
- Tools to extend: `suota_flash.py` / flasher app `is_sy01()` → any PixArt ring (SY01 + SR16).

## Risks
- Same as SY01: no rollback, a crashing image needs SWD.
- Unknown: SR16 PPG / accel parts (SpO2 needs red + IR: maybe not the HX3918 setup).

## Decompile test of 2.5.5 (2026-12-08): PASS
- Full table: `re/address_map.md`. Tools: `tools/fwmatch.py` (validate / map), `thumbdis.py`,
  `callers.py`, `extra.py` (conda env `sy01-patch`, + numpy). No Ghidra needed so far.
- Reference images in `../SY01/stock_fw/` (git-ignored): SY01 30330200 **2.5.9** (from
  `getOtaListByModel?model=30330200`, sum16 0x3BCF = friend's) + our SY01 2.1.4.
- All 48 addresses of the SY01 LibRing patch found in 2.5.5 (42 cross-checked from two
  references, 5 conflicts settled by hand, 6 build-script items).
- SR16 2.5.5 is a sibling of SY01 2.5.9: same GATT table bytes, same layout offsets, same
  HX3918 + accel drivers, free scratch RAM above the stack.
- Next: `SR16/patch/` = copy of SY01/patch with these addresses (+ verify.py stubs), build
  stage 1 (`LibRing_SR16_7A2`), Unicorn gates, then a live test with the user's OK.

## Display (2026-12-08)
- Online: **nothing** documented (no teardown, no FCC photos, no repo).
- Found in 2.5.5: **charlieplexed LED matrix**, 5 cells × 5×7 = 175 LEDs, 14 GPIOs, 1 LED at a time.
- Framebuffer 0x20002C9C (1 byte per dot). Details + full LED map: re/display.md.

## Stage 1 (2026-12-08)
- `patch/` = port of SY01/patch: build + all Unicorn gates **PASS** (patch/README.md).
  - 2.5.5 quirks: 0x0BC0 service kept (LibRing at 0x48); stock B002/0BC1 notify without CCCD.
- Live, read-only `info`: the PixArt OTA receiver answers (`23 -> 0e092300 370238023a d371`:
  boot record tag not ASCII, factory value?). Ring RSSI -70..-78 on the charger.
- Laptop BlueZ has the SR16 **bonded** (Paired: yes). Phone not on adb.
- LIVE (user OK, 4 flashes, ~140 s each, RSSI ~-73 on the charger):
  1. 2.5.0 -> **stock 2.5.5** (`--ver 2.5.5`): boots, tag "2.5.5", sum16 0x7536. 2.5.0 is gone.
  2. -> **stage 1**: adv name **LibRing_SR16_7A2**; diag ping 'S6' OK, HX3918 0x27, accel addr 0x18;
     banks **0x1E000 / 0x4F000** (= SY01, stride 0x31000); battery 4406 mV, charging, 100 %;
     GATT: LibRing 128-bit service at 0x48, HID gone; one connection held 62 s, 20/20 pings.
  3. -> stock 2.5.5 again (name "SR16"): the way back works from our firmware.
  4. -> **stage 1** again: the ring is left on stage 1 (name, ping, battery re-checked).
- First `info` after a flash may say "link closed": rescan, then retry.

### Button bug on stage 1 (found + fixed 2026-12-08)
- Symptom (user): button presses blink the screen; the mode doesn't change; sometimes a blinking "0".
  Animation, charging screen and red PPG LED while charging: OK.
- Bisect (live, button tested by the user each time):
  - stock 2.5.5: good, connected or not. Stage 1 without the adv hook: **good**.
  - adv hook without the RAM name write: bad. Adv hook passing the stock data through: **good**.
- **Cause:** the scan response buffer at 0x20002062 is only **26 B** (a stock struct starts at
  0x2000207C, used by 0x1001C774..0x1001CB6C). Our SY01 scan response was 29 B
  (manufacturer data 11 + 128-bit UUID 18): it overwrote 3 bytes of that struct.
  - Adv buffer 0x20002043 is 31 B: our 21 B (flags + name) fit.
- **Fix:** scan response = 0xFFFF manufacturer data only (11 B). No 128-bit UUID: the apps find
  rings by name. verify.py `boot_adv` now fills 0x2000207C with a pattern and checks it stays.
- Not the cause: advertising restarts ~40/min (stock does the same), stack depth, RAM name write.
- Fixed stage 1 flashed + re-flashed over itself: name LibRing_SR16_7A2, button good (user).
- Debug build options kept: `--skip-hook adv`, `--adv-passthru`, `--no-ram-name`.
- Phone camera (adb, Samsung camera app + `screenrecord`) looks at the ring screen: I can record it.

## Stage 2: accelerometer (2026-12-08, LIVE, ring left on it)
- Same as the SR08 for the web apps: LibRing service UUIDs, 8-byte accel notification
  (x, y, z big-endian, ~2048 counts/g, range 3, RSSI 127), 1-byte button notification.
- **Slow-interval gate:** the stock firmware asks for 187.5 ms once per connection (event 0x8000,
  0x1000ACA4; also 0x1000F200 -> 0x1000F228). That allows ~5 notifications/s: 5 s at ~5/s after
  each connection. New hooks skip both requests while a sensor streams.
- **Accel timer 20 ms** (was 200 ms in the SY01 port): 200 ms gave bursts of 10 samples every 200 ms
  (jerky gesture app). 20 ms: one sample per read, ~2 holes of 40 ms per second (timer vs sensor
  clock). **10 ms and 15 ms stall** the stream after 2-8 s (stock tick work starves the main loop),
  then the ring may reboot.
- **Retry the fast interval after 15 drops** (was 50): Chrome on Linux was slow for ~5 s at the start.
- **Touch button = GPIO 10** (IRQ callback 0x1002AFF4, read 0x100164D8). Notified on each change
  (1 = touched), like the SR08. The stock UI keeps the button (modes, screen saver: long press).
  The touch-state struct at 0x2000207C is what the 29 B scan response overwrote (stage 1 bug).
- Live: 49-50 samples/s, gaps 10-30 ms; 90 s stable; user: gesture recognition "good enough",
  button seen in the app.
- **Open:** 1 reboot in ~6 min of streaming (diag reads during the stream, not reproduced in 3 × 60 s).
- Stage 3 (PPG): see "Stage 3" below.
- Next: stage 3 (PPG), SR16 in the apps (flasher skip, PPG settings).

## Camera tests + simulated touch (2026-12-08, live on the ring)
- Tool: `tools/ringcam.py` + `tools/README_ringcam.md`. Phone camera app + `adb screenrecord`,
  BLE script on the same clock, video analysis (display on, glitches, red PPG LED).
- Patch additions (stage 2): Control Point `A1 lvl 00` = simulated touch (hooks the 2 stock reads of
  GPIO 10: 0x1001976C poll, 0x1002AFF8 IRQ callback; rising edge runs the callback 0x1002AFF4 from
  the main loop); `A0 op arg` op 2..23 = RAM peek (6 B). Stage 2 ends 284 B below 0x2F000.
- **scrcpy camera is a trap** on the Note 10+: image stale after ~0.5 s (noisy, looks live).
- Stock touch logic (all checked live, real and simulated touches give the same RAM traces):
  - poll 0x10019768 every ~0.1 s; > 20 ticks = long press; events -> 0x1001D9A0(0 short / 1 long).
  - 0x200022E2 = screen on, 0x200022E7 = UI awake, 0x2000235A = 2 (setting; screen saver?).
  - Screen off: tap ignored, long press = time, then date. Screen on: tap = next page
    (steps "0", "STEP", battery "86"), tap on the last page = off.
  - **On the charger** (0x200022D4 = charge state, 2 here; 0 off the charger): tap ignored,
    long press = **charge screen** (battery icon + "100"), taps don't change it.
    Cause: the charger task 0x1001F740 calls 0x1000DB78 every tick; it reads the charger detector
    0x1001F6DC (ADC, 0 none / 1-2 plugged, debounced) and, while plugged and awake, redraws the charge
    page (0x1001F260 -> page 0x0F via the page setter 0x1001A434; page id at 0x200021E3).
- **Charger test mode** (live OK): while a simulated touch is in use, the 6 calls of 0x1001F6DC return
  0 ("no charger"). The stock unplug handling runs (charge state 2 -> 0, screen wakes with the time),
  then the full UI works on the charger: time, date, steps, STEP, battery, HR, SPO2.
  `A1 FF 00` or a disconnection = virtual plug-in: charge screen again, state back to 2.
  First try (hooking the 21 reads of 0x1000E110 instead) only made the charge screen time out.
- SPO2 page in test mode: the BLE link dropped **once** (no reboot: the ring clock kept running).
  Not reproduced in 3 more runs (1 without, 2 with the accel stream). The stock SpO2 measurement
  costs the accel stream 55-80 samples (~5-8 %) while it runs.
- **Ring clock**: set with the stock RWfit command `02 01 00 YY MM DD hh mm ss` (AB frame, CRC-16/ARC)
  written to handle 0x3E (kept by the patch): `../shared/pixart/tools/libring.py time ADDR`; ringcam.py does it
  at each test. The clock survives OTA reboots.

## Stage 3: PPG (2026-12-08, LIVE, ring left on it)
- Too big for the old 0x2F000 limit (0x2F0C8). That limit was our own margin: the live flash map is
  settings 0x1000, bank A 0x1E000, bank B 0x4F000 (0x31000 each, B ends at 512 KB).
- Friend's layout (live on 30330200 / 2.5.9): boot, advertising, GATT, diagnostics, FF01 OTA recovery
  below 0x2F000; on-demand sensor code (plain .text) may run into sector 47, up to 0x30000.
  build.py checks both limits (always-on part ends 0x2E76C); verify.py gate "sector47": no instruction
  at >= 0x2F000 runs in the boot/adv, hooks, button, GATT and OTA gates (mutation-checked).
- Flash with `ota.py ... --max-size 0x30000` (its default stays 0x2F000).
- Live, on the charger, no finger: PPG 9.8 packets/s (4-6 samples, 25 Hz); accel + PPG for 60 s:
  accel 49.5/s (max gap 45 ms), PPG 9.6/s (max gap 120 ms). Simulated touch, charger test mode,
  stock HR + SPO2 pages all OK on stage 3; PPG still streams after the stock SpO2 measurement.
- Next: SR16 in the web apps (flasher skip, PPG settings), PPG with a finger.

## App structure: stage 4 (2026-12-08, LIVE, ring left on it)
- `app/`: main.c + libring.h/.c + 5x7 font (X11 public domain, 1 char per cell).
- Stage 4 = stage 3 + app: hook of `bl 0x1001A660` in the display timer IRQ (0x10020F8A); the app
  scans the framebuffer itself while on (Control Point A2). Camera: "LibRing" scrolls.
- The app draws into its own buffer (stock UI unseen: no stray "0") and caps the stock idle count
  0x200021F8 at 3 (timeout at 5 in the UI tick 0x10019E28): no screen timeout. App off = screen off
  (blank + idle count 0x7000, the stock timeout path does the rest); a long press brings the stock
  UI back. Details: app/README.md.
- 16 grey levels (per-dot on-time, own copy of led_on) + long press = stock UI back: live; levels
  not calibrated (the phone camera saturates).
- `Makefile` + `tools/gif2ring.py`: `make flash GIF=x.gif` plays the GIF on the ring (live with
  the wave example, standalone: the app now survives the BLE disconnect).

## Flash space outside the firmware (2026-12-08)
- Live flash descriptor (RAM 0x200005ED): boot record 0x40, table 0x500, settings 0x1000,
  **stock user data 0x2000..0x1E000** (28 sectors), bank A 0x1E000, bank B 0x4F000 (512 KB flash).
- Static: user-data erase = 0x1000E090(n) -> 0x1001FA74 (ROM erase 0x5443 at 0x2000 + n*4 KB,
  bounded below bank A); read = 0x1001ECCC (ROM read 0x5359). The 20 erase sites cover stock
  sectors 1..17 and 20..25; **never erased: 0, 18, 19, 26, 27**. User-data writes go through other
  ROM calls (the only 0x53C1 flash_write call is the OTA one, 0x1001E050).
- Live: new read-only diag `A0 18 n` (sector summary) + `../shared/pixart/tools/libring.py flashmap ADDR FILE`
  (saves FILE.json, marks changed sectors on the next run). First map: recordings/flashmap_1.json.
  Stock sectors 0 and 18 hold 1 and 4 bytes (written once?); 19, 26, 27 are erased.
- **Candidates for animations: 0x1C000..0x1DFFF (stock 26-27, 8 KB) and 0x15000 (stock 19, 4 KB)**:
  never erased by the stock code and erased now. To confirm: re-scan after a day of normal use
  (steps, HR, sleep, a sync with the stock app) and check they stay erased.
- Also erased: the last sector of each bank (0x4E000, 0x7F000), but an OTA of a bigger image
  would take them.

## Accelerometer for apps + fluid (2026-12-09)
- Stage 4: while the app is on (magic, not closing), the accel tick hook switches the stock accel to
  50 Hz (same mode as BLE streaming) and the batch hook keeps the latest sample in the app state
  (+104 x,y,z, +110 count): `lr_accel()`. Measured 49 samples/s. Bug found live: the main loop put
  the 500 ms timer back whenever no BLE client wanted the accel (now skipped while the app wants it;
  gate "display" runs main-loop passes to catch it).
- Axes: 1 g ~ 8192 raw (+-4 g range). X along the finger (screen top up = +1 g), -Y = long side's
  right end down (mirrored screen, [0x200021E0] = 0), Z out of the screen.
- App screen is now packed 4 bits/dot (88 B) to free RAM for `lr_vars()` (140 B).

## Web apps with the SR16 (2026-12-09, test Chrome over CDP, local copy of the site under /LibRing/)
- Accel ~48/s: camera, perlin, gesture, sleep, music, multi-ring (+ button). PPG page: 9.8 packets/s,
  SR16 handled like the SY01 (manual current 16, no ring heart rate, "no temperature on this ring").
  Flasher: skips the SR16 (PixArt OTA). multi-ring: battery read OK; no ring-to-ring RSSI (SR08 only).
- Fixed: battery "charging" flag read 0x200022E2 (= screen on) -> charge state 0x200022D4
  (live: 1 on the charger, 0 off it with the screen on).
- Open: once, the first Chrome connection right after a flash streamed only 3/s (not reproduced in
  3 runs); the accel packet's RSSI byte is 127 (unknown) on the SR16; `libring.py` sometimes
  fails its first ATT read ("att:"), a retry works. Pre-existing: sleep-recognition page exception
  (`nav-classify` missing).

## Triple tap + power pause (2026-12-09, live on the ring)

- **Triple tap** (app off, stock screen on): 3 presses of 2..53 display calls (15..400 ms), all
  within 200 calls (~1.5 s) -> app on. Detector `tap_detect()` runs in the display hook (always-on
  part: it reads the touch with `patch_touch_read`, not `lr_button`, which may sit in sector 47).
- The **display hook does not run while the screen is off**, and the stock only wakes the screen
  on a **long hold** (a 0.12-0.6 s simulated tap did not wake it). So from screen off: hold until
  the screen lights, then triple tap. The hold itself is too long to count as a tap.
- `0x200022E2` is **not** a general screen-on flag: it stays 0 after a touch wake (set by the
  long-press wake path 0x10010D98 only). Wake detection uses the stock idle count
  (`0x200021F8`, seconds since the last touch): last seen >= 3 then lower = wake.
- The cached tick at `0x200022C0` (written by 0x10020E98) read 0 live: not a usable clock.
- Live test over BLE: a simulated tap (`A1 1`, `A1 0`, with responses) takes ~0.75 s, so 3 taps
  barely fit the window; write-without-response on the Control Point broke the link (ring fine).
- **Pause**: app on + no touch + |acc - ref| sum <= 650 raw (~0.08 g) for 810 frames (~30 s)
  -> closing = 2, blank, stock idle count 0x7000 (stock screen-off path), accel back to 500 ms
  (`app_wants_acc()` is false while closing). Next screen-on -> resume (closing 0, press = 255:
  ignore the button until released, so the waking long press does not exit the app at once).
- **Library API static in the patch** (`LR_API static`): functions an app doesn't use are dropped
  (fluid: patch 9504 -> 8444 B with the new code).

## Night tests 2026-12-09: stock install from the browser, RSSI, advertising, flasher speed

- **Stock SR16 in the web flasher** (Chrome 158, Linux): the chooser finds it (filter `SR16`),
  but the update fails: "No Services matching UUID ff00". BlueZ connects, then the stock ring drops
  the link within ~3 s (it is a HID ring and asks for pairing); `bluetoothctl pair` ->
  AuthenticationFailed. The flasher now says so and points to `make flash` (nothing written).
  Not tried: Android / macOS Chrome. Ring restored with `make flash` (ota.py path still fine
  on a stock ring: 2.5.5 flashed and replaced again tonight).
- **RSSI**: the stock image never reads RSSI (no HCI 0x1405, no strings). RAM 0x20000000-0x800
  dumped 5x over 20 min (connected, ring still): only 2 bytes change, none RSSI-like. The link
  layer's state is elsewhere (ROM). Peeks give ~9 B/s: a whole-RAM dump = ~1 h.
  Next ideas: a diag op that reads ROM (0x0-0xFFFF) to disassemble the link layer, or a faster
  "changed bytes" RAM scan done on the ring.
- **Advertising**: report gaps are multiples of ~626 ms (BlueZ drops reports whose signal is
  unchanged) -> stock interval ~625 ms (SR08 LibRing: 100 ms). Already low power.
- **Flasher speed**: the SR16 image is the whole firmware (~192 KB vs ~61 KB on the SR08). The
  ring sets 100 B chunks with an ack after each (PRN 1): ~2000 round trips of ~65 ms = ~130 s.
  Overrunning the ack hangs the ring. Faster = a shorter connection interval during the update.

## Stock SR16 first install from Android Chrome (2026-12-09 afternoon, LIVE)

- **Works**: Galaxy Note 10+ (Android 12), Chrome 158, local flasher served via `adb reverse`:
  chooser lists "SR16", Update -> V0.8 written in ~2.3 min, rebooted, reconnected as LibRing
  ("updated and running", battery read). Then `make flash` put the latest build back + clock set.
  (The row keeps the name "SR16": Android caches device.name.)
- Chrome DevTools on Android can't answer the device chooser (no DeviceAccess events): tap it via
  adb (`uiautomator dump` fails while the chooser is up; use a screenshot for coordinates).
- **Stock radio-off flag** `0x200022E7` (read by 0x1000E268): after a disconnect the stock restarts
  advertising only if it is set, else radio off (0x1001F69C -> ROM 0x2FFC). Set by 0x10010D78
  (wake from screen off, 0x10010D30), cleared by 0x10010D24 (power-off routine 0x10010CDC, called
  from the battery/charger state machine). Adv start = 0x10013E10 (interval 125*8 = 1000 units).
- Today the stock ring looked silent for ~30 min to the laptop (bleak + bluetoothctl, after
  `bluetoothctl block`/unblock), while the user's phone saw it after a wake from screen off; a
  restart of the laptop's Bluetooth fixed the laptop side. Don't trust one scanner alone.
- Flashing stock firmware loses the ring clock: run `libring.py time ADDR` after.
- Retest (2026-12-09 ~16:00, laptop adapter power-cycled first): `bluetoothctl pair` **works**
  (last night's AuthenticationFailed = stuck adapter). Chrome for Linux still fails when paired:
  BlueZ connects, resolves services, the ring drops the link after ~5 s; same with
  `bluetoothctl connect`. Suspect: BlueZ's HID (hog) plugin on the stock HID service. Not tested
  (needs root): bluetoothd without the input plugin.

## Hold gestures, reboot, bulk read, clock (2026-12-09 evening, LIVE)

- **Triple tap replaced** (user's TODO): a press that **began on the stock time page (page id 1 at
  0x200021E3)** and lasts >= 200 display calls or >= 2 s turns the app on; `press = 255` so the same
  hold can't exit it. Live: app on after ~1.5 s and kept on through a 27 s hold.
- Stock page ids (taps from page 1): 1 -> 0x1B -> 0x11 -> 0x04 -> 0x05 -> 0x12 -> 0x0F (charge screen) -> 1.
- **Display call rate varies**: ~130/s, but ~19/s during some simulated holds; and during a long
  (simulated) hold the stock idle count rises, the screen turns off after ~5 s and the display hook
  stops. So timers in the display hook are unreliable.
- **Stock clock = seconds since 2000 (local), u32 at 0x20002448**, ticks 1/s, **reset at every
  reboot** (flash, AIRCR) to ~773755200 (2024-07-08): this is why the time got lost (NOTES said it
  survived OTA reboots: wrong). `make start`/`make flash` now set it (`make time` alone).
- **10 s hold = reboot** from the main loop (`app_main_step`, runs with the screen off too):
  `hold0` (app state +111) = 0x80 | seconds & 0x7F at press start; >= 10 s -> `sys_reset()`
  (AIRCR SYSRESETREQ). Live: link lost after 10-11 s, clock back to its boot value, app off.
  (sys_reset ends with a CPUID spin: with a plain `for(;;)` clang drops the code after the call,
  which broke the emulator stub.)
- **Bulk read `[A4, a, b]`** + Control Point read: up to 128 B (MTU - 1) from ROM (a bits 6:5 = 0),
  RAM (1) or mapped flash (2); offset = ((a & 0x1F) << 8 | b) << 6. `libring.py dump ADDR
  START LEN FILE`: 32 KB of RAM in 168 s (was ~1 h with 6-B peeks).
- The laptop adapter got stuck again after many connect/scan cycles: `bluetoothctl power off/on`.

## Faster updates, RSSI (full RAM + ROM), power estimate (2026-12-09 evening)

- **Faster PixArt OTA**: data chunks as ATT write commands (no write response); the ring's
  checksum ack (17) after each PRN group still paces them (PRN 1, 100 B chunks: no overrun).
  `ota.py --fast`: 97 s instead of 131 s (default in `make flash`). Web flasher
  (writeValueWithoutResponse for data): upload ~100 s instead of ~132 s, live on Chrome/Linux.
  Next lever: the connection interval during the update (not measurable without btmon/root).
- **RSSI**: 5 full RAM dumps (32 KB each, bulk read, ring connected, laptop ~0.5 m): 1374
  changing bytes, **none signed -100..-30**; a few 30..100 values in the stack area only.
  **Mask ROM dumped** (64 KB, scratchpad only, not in git): valid vector table (SP 0x20001B80,
  reset 0x70DD), only ~30 KB used, flash routines (0x5358...), no HCI 0x1405 / RSSI. The link
  layer's RSSI is probably only in radio registers: not reachable without the radio register map.
- **Power, advertising 0.625 s vs 1.25 s** (estimate, not measured): an advertising event (3
  channels + scan response for active scanners) costs ~10-20 uC -> ~16-32 uA at 0.625 s vs
  ~8-16 uA at 1.25 s: saves ~8-16 uA. Against an idle ring average of maybe 100-200 uA (sensors,
  RTC, display wakes), that's ~5-10 % more battery life; with the screen on (mA) it's noise.
  Cost: slower discovery and reconnects (web apps, flasher). The interval is the immediate at
  0x10013E1E (`movs r2,#0x7d; lsls r2,#3` = 1000 units): a 1-instruction patch if wanted.

## RSSI hunt in the radio registers (2026-12-09 evening, LIVE)

- Similar chip with a datasheet = PAR2801 (PAJ2801UA-40 module manual): no register map. The
  PAR2860 SDK (`SY01/ref/BT_beacon_PAR`, ARMCM0.h): LL_BASE 0x40020000, MDM_BASE 0x40030000,
  radio regs indirect via 0x40000018 (RF_ADDR, RF_WDATA, RF_RDY, RF_RDATA at +4).
- Bulk read region 3 = peripherals. Both blocks repeat every 256 B. Reading **0x40020080-FF drops
  the link** (no reset; likely the packet buffer/FIFO); 0x40020000-7F and 0x40030000-FF are safe.
- 40 snapshots at 5 cm and at 3 m (new connection each): **no byte follows the distance**.
  0x4002000F ~41 both; 0x40030026 ~119/117 (55 in an earlier connection); 0x40030028 noisy
  124..172 both; 0x40020025 = 12 / 15 / 10 per connection (hop increment, 5..16); 0x40020020 counts.
- Left: the 0x40020080 block word by word, the indirect radio registers, or the scan-report code
  of the BLE lib in the stock image (writes gap_scan_report_evt.rssi) to see where it reads it.

## RSSI register found, and the ring locked out of BLE (2026-12-09 night)

- **Desk study**: ROM 0x1E8A builds the BLE lib's scan report and stores the value of ROM getter
  **0x5748 = modem register 0x40030026** at offset 40 = `gap_scan_report_evt_t.rssi`. So the RSSI
  register is 0x40030026 (raw format unknown). The ROM and the stock RX event handler 0x10009454
  read it right after a packet; read later over BLE it holds ~idle values (55, 119/117: no
  near/far change).
- Also found: ROM 0x61C4 = radio (indirect) register read (0x40000018 addr, 0x4000001C data),
  0x61E4 = write; RX packet bytes come from LL+0xC4 (FIFO port: why reading 0x40020080-FF drops
  the link); ROM 0x6222 = getter of LL+0x0F (unused by the stock code).
- **Mistake**: to capture the value at RX time, the build replaced the pointer 0x5749 at
  0x100095CC with a patch function. The stock code ALSO loads that literal at 0x100095C2 and adds
  0xEE = **ROM 0x5836, the connection setup** (CONNECT_IND, when [0x2000296C] == 0; the flash copy
  0x10008E5C otherwise). With the hook it jumps into patch_display code -> every connection fails
  (the ring seems to reboot, advertising continues, version acd280d). OTA impossible: **SWD or
  another recovery needed**. The hook is disabled in build.py (WORDS empty) with a warning.
- Lesson: before replacing any literal, list every instruction that loads it (here 2 loads).

### Recovery study: mask ROM boot (2026-12-09 night, desk only)

- ROM reset 0x70DC -> SystemInit (16 MHz) -> 0xC0 (SP 0x20001B80, scatterload) -> **main 0x580**.
  Fault vectors forward to the flash vector table; 0xD4 jumps to flash (SP 0x10000000, reset 0x10000004).
- main: pin mux 0x65FA(1), UART0 init **115200** (baud index 8, ROM 0x63E0), then polls UART0 RX
  (0x6488, 0x500100D0) **120000 times** (~0.1-0.2 s): byte **0x62 'b'** -> answer, enter the
  **download mode 0x666** (then expects 'c' 0x63, then HCI-like packets: 0x7B8 builds 0x0E
  Command Complete events). Otherwise boot record check (magic 0x093A, 0x200005ED) -> flash.
- Boot pin mux (one byte per pad at 0x50001060; codes 3 RXD0, 4 TXD0, 5 RXD1, 6 TXD1): chip config
  bit 7 set -> **UART0 RX pad 12, TX pad 14**, else **RX 15, TX 16**; UART1 RX 0 / TX 1.
  On the SR16, pads 0, 1, 12, 14, 16 are **display LED lines** (re/display.md): inside the ring.
- No software path found: the connect-path flag [0x2000296C] has no writer in the stock flash.
  **Recovery = open the ring**: UART (3 wires + GND, 'b' at power-on, then the ROM download
  protocol, still to decode) or SWD.
