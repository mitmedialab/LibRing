# SR16 app: write ring code simply

Status (2026-12-08): **LIVE on the ring as stage 4**: `main.c` scrolls "LibRing" (camera frames:
`first_libring_camera.png`). Build `cd ../patch && python3 build.py --stage 4`, flash with
`ota.py flash ... --ver 2.5.5 --max-size 0x30000`, start with Control Point `A2 01 00`
(`ringcam.py` script step `app on`). Off with `A2 00 00`, at disconnect and at boot.
App off = **screen off** (the stock way: the app goes blank and sets the idle count to 0x7000, the
next UI tick turns the screen off); the next stock wake-up (long press: a tap is ignored while the
screen is off) shows the stock UI again. Camera checked, labeled videos in `recordings/`.

**Grey levels (16) + long press: live** (video `recordings/ringcam_20261208_220829_labeled.mp4`):
the demo scrolls "LibRing" then shows a ramp (levels 0..15); a long press (~1.5 s) gave the screen
back to the stock UI after 1.7 s. Levels = per-dot on-time (`APP_ONTIME`, stock units, 20 = stock
brightest), driven by `app_led()` (copy of the stock led_on). **Not calibrated**: the phone camera
saturates on the LEDs (column profile only ~140 -> ~180 across the ramp); the fixed GPIO-call
overhead per dot probably makes the low levels too bright. `/` and `%` work in app code
(`__aeabi_*div*` in the patch).

How it works: the display timer interrupt (0x10020F74) calls the stock refresh 0x1001A660 every 5th
tick; stage 4 hooks that call. While the app is on, it scans the framebuffer itself (one cell per
call, stock `led_on`) from the app's **own buffer** (`lr_cols()`, 1 byte per column), and calls
`app_loop()` once per frame. The stock UI keeps drawing into its framebuffer, unseen (no stray "0").
The stock screen timeout is held off: the UI tick 0x10019E28 counts idle ticks in 0x200021F8 and
turns the screen off at 5 (0x1001ED6C); the app caps the count at 3 (camera: 22 s, no timeout,
`libring_22s_no_timeout.png`). App RAM: 128 B at 0x20007EC0 (power-up noise on the live ring =
unused; now 256 B: header, packed screen, latest accel sample, `lr_vars()` 140 B). verify.py gate "display" (also: the app never writes the stock framebuffer).

**Fluid simulation: live** (2026-12-09, `examples/fluid.c`, `make flash APP=app/examples/fluid.c`):
22 water particles at sub-pixel positions, pulled by the accelerometer (`lr_accel()`, 50 Hz while
the app runs), kept apart so they slide like water (not sand), drawn with grey levels over their 4
nearest dots, with dim spray above the surface when they move fast. ~34k instructions per frame in
the display interrupt (avoid `/` by non-powers of 2 in loops: the soft divide cost 28k).
Accelerometer axes (measured): 1 g ~ 8192 raw; ring **X** = along the finger (screen top <-> bottom,
+1 g when the screen's top points up), ring **Y** = along the long side (-Y = right end down), Z out
of the screen. `lr_mirrored()` = the stock shows the screen turned 180 degrees (hand setting): flip x/y.

## Quick start
```
cd SR16
make flash                          # build + verify + flash (~4 min) + app on
make flash GIF=app/examples/wave.gif  # with an animation (GIFFLAGS="--bits 1 --stretch --invert")
make flash APP=app/examples/fluid.c # another app source instead of app/main.c
make start / make stop              # app on / off over BLE (wakes the screen if it is off)
make scan                           # rings around: address, name, signal
make map                            # what fills the firmware image (ASCII bars, free space)
make noanim                         # back to the LibRing demo
```
The app keeps running after the BLE disconnect; a long press (~1.5 s) gives the screen back to the
stock UI.

**Back to the app from the stock UI: hold ~2 s on the time page** (the first page when the screen
wakes). From screen off: hold until the time shows, keep holding ~2 s more. The hold that starts
the app doesn't exit it again (it is ignored until released).

**Reboot: hold ~10 s** (from anywhere; the app exits after 1.5 s, keep holding). A reboot resets
the ring clock: `make start` (also run by `make flash`) or `make time` sets it again.

**Power pause:** after ~30 s with no touch and no tilt, the app pauses: screen off the stock way,
accelerometer back to the stock 2 per second. The next screen wake (long press) resumes the app
where it was (the waking press is ignored until released). Animations (2026-12-08): `examples/wave.gif` (16 levels, smooth to the eye) and
`examples/bounce.gif` (1 bit) played live, standalone. `make flash` prints its 4 steps, each emulator
gate and the flash progress. Note: `GIF=` always reconverts (a file-date rule once kept the old
animation); `anim.h` names its source GIF on line 1.
Flash budget: ~1.2 KB free below 0x30000 with the wave (1056 B): ~45 1-bit or ~12 4-bit frames more.

| File | What |
|---|---|
| `main.c` | your app: `app_setup()` once, `app_loop()` often. Example: scrolling "LibRing" |
| `libring.h` | the API: display (25 x 7 dots, 16 grey levels), time, button, battery, accelerometer |
| `libring.c` | display helpers over the app's own screen (4 bits per dot, 88 B, = the 4-bit frame format) |
| `font5x7.txt` | the font, editable by hand ('#' = LED on); from the X11 5x7 font (public domain) |
| `font5x7.h` | generated by `../tools/mkfont.py`: do not edit |
| `anim.h` | generated by `../tools/gif2ring.py` (`make GIF=...`): the animation main.c plays |
| `../Makefile` | `make`, `make flash`, `make start`, `make stop`, `make noanim` (run in `SR16/`) |
| `examples/` | test GIFs (made by script): `bounce.gif` (1 bit), `wave.gif` (16 levels); `fluid.c` (water) |

One character = one 5 x 7 cell, so 5 characters fit; longer text scrolls.

## Next steps
1. Calibrate the grey levels (eye, or camera with low exposure); maybe a longer max on-time.
2. Frame rate measured: **~27 frames/s** (frame counter +120 in 4.5 s; 5 cells per frame = ~133
   cell scans/s, same as the stock scan). `lr_millis()` ~ `lr_frame() * 37` until a real clock.
3. (done: grey levels, 16 per dot; brightness byte 0x2000235A = 1/2/3 -> stock on-time 1/10/20)
4. (done: GIF -> `anim.h` with `make flash GIF=...`) Next: upload animations over BLE (web app).
5. (done 2026-12-09, emulator-checked: compressed playback = raw playback, 150/150 frames) Frames are
   **delta + run-length** compressed when smaller (`gif2ring.py --rle auto|on|off`, `lr_anim_rle()`):
   bounce 400 -> 144 B, scrolling text 1000 -> 787 B; the wave (every dot changes) stays raw.
