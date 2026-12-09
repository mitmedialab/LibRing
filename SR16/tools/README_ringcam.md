# ringcam.py: film the SR16 and drive it from the PC

The phone (USB, adb, here a Galaxy Note 10+) films the ring with its **camera app** and records its own screen
(`adb screenrecord`, real time). At the same time the ring takes **simulated touches** over BLE, and the video is
measured afterwards.

Needs: the ring on our patch (stage 2+, LibRing_SR16_XXX), `adb`, `ffmpeg`, numpy.
The phone screen turns on during a recording (kept on while on USB), then goes back to sleep.

## Commands

```sh
./ringcam.py snap                           # one frame: check the framing / --roi
./ringcam.py record 10                      # 10 s video
./ringcam.py touch 38:00:00:00:B7:A2 tap    # tap | long | press | release | real
./ringcam.py peek 38:00:00:00:B7:A2 0x200021D4 8      # read ring RAM
./ringcam.py test 38:00:00:00:B7:A2 "fast; wait 2; long; wait 6; tap; wait 3; slow"
./ringcam.py analyze ../recordings/ringcam_....mp4
```

- Videos and `.json` results go to `SR16/recordings/` (git-ignored).
- `test` opens the camera app, connects, sets the ring clock (stock RWfit command), starts the video, runs the script,
  stops the video, then analyzes it. `sr16_libring.py time ADDR` sets the clock alone.
- `--roi x,y,w,h`: the display box in the 2280x1080 screen video. Default: ring on the charger (2026-12-08 setup).
  Check it with `snap` when the phone or the ring moves.

## Script steps (`;` between steps)

| Step | Does |
|---|---|
| `wait S` | sleep S seconds |
| `tap` / `long [S]` | touch 0.3 s / 5 s (the stock long press needs ~2 s: 20 poll ticks of 0.1 s) |
| `press` / `release` | touch on / off |
| `real` | give the touch back to the real pin (a disconnection does it too) |
| `peek ADDR [LEN]` | read RAM |
| `watch ADDR:LEN[,ADDR:LEN] S` | read again and again for S seconds, log the changes |
| `fast` / `slow` | accel stream on / off: the patch keeps a fast BLE interval, peeks ~10x faster |
| `cue TEXT` | bell + spoken text + desktop notice, for a person at the ring |

## Analysis (inside `--roi`)

- `display_on`: time spans with **blue** LED pixels (the display).
- `display_glitches`: single dark frames while the display is on (fades and page changes are skipped).
- `ppg_red_on`: spans with **red** pixels (PPG LED, if the camera sees it).
- `display_pixels_per_s`: blue pixel count per second.
- `events`: the script steps, on the video clock (± 0.2 s; checked: long press at 2.06 s → display on at 3.87 s).

## Ring side (patch, Control Point 0x686A)

| Write | Does |
|---|---|
| `A1 01 00` / `A1 00 00` | simulated touch on / off: the stock touch code reads this instead of GPIO 10 |
| `A1 FF 00` | back to the real pin |
| `A0 op arg`, op 2..23 | RAM peek: read gives `A0 op` + 6 bytes at `0x20000000 + (op-2)*0x600 + arg*6` |

The rising edge also runs the stock GPIO 10 callback (0x1002AFF4), as the real interrupt does.

**Charger test mode**: from the first `A1` write until `A1 FF 00` or a disconnection, the ring believes it is
**off the charger** (stock: on the charger only the charge screen shows, taps are ignored). Entering it wakes the
screen (stock unplug handling); leaving it shows the charge screen (stock plug-in handling).
Start scripts with `release` to enter it, and wait ~12 s if the screen must be off first.

## Stock UI (what the camera sees)

- Screen off: tap ignored (screen saver); long press (~2 s) = time, then date.
- Screen on: each tap = next page: steps, "STEP", battery, "HR", "SPO2"; the screen goes off after a few seconds.
- The SPO2 page dropped the BLE link once (open).

## Pitfalls (found 2026-12-08)

- **scrcpy `--video-source=camera`** (screen off, no app) looked perfect but its image goes **stale** after ~0.5 s
  on this phone: still noisy, so it looks live, but a hand waving in front never shows. Hence the camera app.
- The Samsung camera app **closes itself** after an inactivity timer: ringcam restarts it for each recording.
- Some of the display is on the **far side** of the ring: turn the ring so the lit part faces the phone.
