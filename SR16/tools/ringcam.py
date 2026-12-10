#!/usr/bin/env python3
"""ringcam.py -- film the SR16 with the phone camera (adb) and drive it over BLE.

The phone (USB, adb) shows its camera app and records its own screen (adb screenrecord, real time).
The ring (our patch, stage 2+) takes simulated touches over BLE (Control Point [A1, level, 0]).
Both run together, and the video is measured afterwards: blue pixels = the LED display,
red pixels = the PPG LED.

  ringcam.py snap [OUT.png]                      one frame (to check the framing / --roi)
  ringcam.py record SECONDS [OUT.mp4]            video only
  ringcam.py test ADDR "SCRIPT" [OUT.mp4]        video + BLE script, then the analysis
  ringcam.py analyze VIDEO.mp4 [EVENTS.json]     display / PPG LED timeline of a video
  ringcam.py touch ADDR tap|long|press|release|real
  ringcam.py peek ADDR 0x200021D4 [LEN]          read ring RAM (diag pages A0 02..17)

SCRIPT: steps separated by ";":  wait S | tap | long [S] | press | release | real
        | peek ADDR [LEN] | watch ADDR:LEN[,ADDR:LEN] S (peek for S s, log changes) | fast | slow | cue TEXT
  e.g. "fast; wait 2; tap; watch 0x200021D4:8,0x200022E0:8 4; long; wait 3"
fast/slow = accel stream on/off: the patch then keeps a fast BLE interval (peeks ~10x faster).
tap = touch 0.3 s; long = touch 5 s (or S): the stock long press needs > 20 poll ticks of 0.1 s.
"real" gives the touch back to the real pin (a disconnection does it too).

Options: --roi x,y,w,h (display region in the 2280x1080 screen video; default: setup of 2026-12-08).

Why not scrcpy --video-source=camera (screen off, no app)? On this phone (SM-N975F, Android 12) its
image goes stale after the first ~0.5 s: still noisy, but a hand waving in front never shows.
"""
import argparse
import asyncio
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "shared", "pixart", "tools"))
import libring as S  # noqa: E402  (BLE link through shared/pixart/tools/att; model SR16 by default)

DEFAULT_ROI = (860, 555, 380, 120)   # x, y, w, h of the ring display in the 2280x1080 screen video (on the charger)
OUT_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "recordings"))
PHONE_FILE = "/sdcard/ringcam.mp4"
FPS = 15                             # analysis rate (screenrecord has a variable frame rate)


def out_path(name, ext):
    os.makedirs(OUT_DIR, exist_ok=True)
    return name or os.path.join(OUT_DIR, time.strftime(f"ringcam_%Y%m%d_%H%M%S.{ext}"))


# ----------------------------------------------------------------------------- camera

def adb(*args):
    return subprocess.run(["adb", "shell", *args], capture_output=True, text=True).stdout


def camera_on(fresh=True):
    """Screen on (kept on while on USB), lock screen away, camera app in front."""
    adb("svc", "power", "stayon", "usb")
    adb("input", "keyevent", "KEYCODE_WAKEUP")
    adb("wm", "dismiss-keyguard")
    if fresh or "com.sec.android.app.camera" not in adb("dumpsys", "window", "|", "grep", "mCurrentFocus"):
        adb("am", "force-stop", "com.sec.android.app.camera")   # fresh start: its inactivity timer
        adb("am", "start", "-a", "android.media.action.STILL_IMAGE_CAMERA")   # closes it after ~1-2 min
        time.sleep(3)                      # camera opening, focus, exposure


def phone_sleep():
    adb("svc", "power", "stayon", "false")
    adb("am", "force-stop", "com.sec.android.app.camera")
    adb("input", "keyevent", "KEYCODE_SLEEP")


def start_recording(seconds, fresh=True):
    """Start adb screenrecord; returns (process, time.monotonic() of the first frame, +-0.2 s)."""
    camera_on(fresh)
    p = subprocess.Popen(["adb", "shell", "screenrecord", "--verbose", "--time-limit", str(min(180, int(seconds))),
                          PHONE_FILE], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    t0 = None
    for line in p.stdout:
        if line.startswith("Content area"):
            t0 = time.monotonic()
            break
    if t0 is None:
        p.wait()
        raise RuntimeError("screenrecord did not start (phone on USB? adb devices?)")
    return p, t0


def stop_recording(p, out):
    adb("pkill", "-INT", "screenrecord")   # it closes the mp4 cleanly
    p.wait()
    subprocess.run(["adb", "pull", PHONE_FILE, out], capture_output=True, check=True)
    adb("rm", PHONE_FILE)
    return out


def record(seconds, out, sleep_after=True):
    p, _ = start_recording(seconds + 1)
    time.sleep(seconds)
    stop_recording(p, out)
    if sleep_after:
        phone_sleep()
    return out


def snap(out):
    tmp = out + ".mp4"
    record(1.5, tmp)
    subprocess.run(["ffmpeg", "-v", "error", "-sseof", "-0.3", "-i", tmp, "-frames:v", "1", "-y", out], check=True)
    os.remove(tmp)
    return out


# ----------------------------------------------------------------------------- analysis

def video_frames(path, roi):
    import numpy as np
    x, y, w, h = roi
    w, h = w - w % 2, h - h % 2
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", f"fps={FPS},crop={w}:{h}:{x}:{y}", "-f",
                          "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3).astype(np.int16)
    t = np.arange(len(fr)) / FPS
    return t, fr


def segments(t, on):
    """[(start, end)] of the runs where on is True."""
    out, start = [], None
    for ti, v in zip(t, on):
        if v and start is None:
            start = ti
        if not v and start is not None:
            out.append((round(float(start), 2), round(float(ti), 2)))
            start = None
    if start is not None:
        out.append((round(float(start), 2), round(float(t[-1]), 2)))
    return out


def analyze(path, roi, events=None):
    import numpy as np
    t, fr = video_frames(path, roi)
    r, b = fr[..., 0], fr[..., 2]
    blue = ((b - r) > 60) & (b > 120)          # display LEDs (blue)
    red = ((r - b) > 80) & (r > 150)           # PPG LED (red), if it shows in the region
    nb, nr = blue.sum(axis=(1, 2)), red.sum(axis=(1, 2))
    disp_on = nb > max(50, 0.15 * nb.max())
    # display "glitch": a frame far below its neighbours while the display is on
    med = np.convolve(nb, np.ones(9) / 9, mode="same")
    edge = FPS // 2                            # skip fades: on for 0.5 s before and after
    glitches = [round(float(t[i]), 2) for i in range(edge, len(nb) - edge)
                if disp_on[i - edge:i + edge + 1].sum() >= 2 * edge and nb[i] < 0.5 * med[i]]
    res = {"video": path, "roi": list(roi), "frames": len(t), "seconds": round(float(t[-1]), 2),
           "display_on": segments(t, disp_on), "display_glitches": glitches,
           "ppg_red_on": segments(t, nr > 30),
           "display_pixels_per_s": [int(nb[(t >= s) & (t < s + 1)].mean()) for s in range(int(t[-1]) + 1)]}
    if events:
        res["events"] = events
    return res


# ----------------------------------------------------------------------------- BLE

async def touch(L, level):
    await L.write(S.H["CTRL"], bytes([0xA1, level, 0]))


async def peek(L, addr, n=6):
    out = b""
    while len(out) < n:
        off = addr + len(out) - 0x20000000
        op, rem = 2 + off // 0x600, off % 0x600
        arg, sub = rem // 6, rem % 6
        if not 2 <= op <= 23:
            raise ValueError(f"{addr:#x}: outside RAM")
        r = await S.diag(L, op, arg)
        out += r[2 + sub:8]
    return out[:n]


async def run_script(L, script, t0, log):
    def ev(what):
        log.append((round(time.monotonic() - t0, 2), what))
        print(f"  {log[-1][0]:6.2f} s  {what}", flush=True)

    for step in [s_.strip() for s_ in script.split(";") if s_.strip()]:
        w = step.split()
        if w[0] == "wait":
            await asyncio.sleep(float(w[1]))
        elif w[0] in ("tap", "long"):
            dur = float(w[1]) if len(w) > 1 else (0.3 if w[0] == "tap" else 5.0)
            await touch(L, 1)
            ev(f"touch ({w[0]} {dur} s)")
            await asyncio.sleep(dur)
            await touch(L, 0)
            ev("release")
        elif w[0] == "press":
            await touch(L, 1)
            ev("touch")
        elif w[0] == "release":
            await touch(L, 0)
            ev("release")
        elif w[0] == "app":               # app on|off: stage 4 app owns the screen (Control Point A2)
            await L.write(S.H["CTRL"], bytes([0xA2, 1 if w[1] == "on" else 0, 0]))
            ev(f"app {w[1]}")
        elif w[0] == "real":
            await L.write(S.H["CTRL"], b"\xa1\xff\x00")
            ev("real touch pin")
        elif w[0] == "peek":
            addr, n = int(w[1], 0), int(w[2], 0) if len(w) > 2 else 6
            ev(f"peek {addr:#x}: {(await peek(L, addr, n)).hex()}")
        elif w[0] == "watch":            # watch ADDR:LEN[,ADDR:LEN..] SECONDS: peek again and again, log changes
            regs = [(int(a_, 0), int(n_, 0)) for a_, n_ in (r.split(":") for r in w[1].split(","))]
            until, last = time.monotonic() + float(w[2]), {}
            while time.monotonic() < until:
                for addr, n in regs:
                    v = (await peek(L, addr, n)).hex()
                    if v != last.get(addr):
                        ev(f"peek {addr:#x}: {v}")
                        last[addr] = v
        elif w[0] == "cue":              # cue TEXT: spoken + desktop notice (for a person at the ring)
            txt = " ".join(w[1:])
            subprocess.Popen(["notify-send", "-u", "critical", "ringcam", txt])
            subprocess.Popen(["pw-play", "/usr/share/sounds/freedesktop/stereo/bell.oga"], stderr=subprocess.DEVNULL)
            subprocess.Popen(["spd-say", "-w", txt], stderr=subprocess.DEVNULL)
            ev(f"cue {txt}")
        elif w[0] in ("fast", "slow"):   # accel stream on/off: our patch keeps a fast BLE interval
            await L.write(S.H["ACC_CCCD"], b"\x01\x00" if w[0] == "fast" else b"\x00\x00")
            ev(f"{w[0]} BLE interval")
        else:
            raise ValueError(f"unknown step {step!r}")


def script_seconds(script):
    t = 0.0
    for step in [s_.strip().split() for s_ in script.split(";") if s_.strip()]:
        if step[0] in ("wait", "watch"):
            t += float(step[-1])
        elif step[0] in ("tap", "long"):
            t += float(step[1]) if len(step) > 1 else (0.3 if step[0] == "tap" else 5.0)
        else:
            t += 0.3
    return t


async def test(addr, script, out):
    S.load_handles()
    camera_on()                              # before connecting: the camera app needs ~3 s
    async with S.Link(addr) as L:            # connect first: the video starts with the ring connected
        await S.set_time(L)                  # ring clock = PC local time (it shows on the screen)
        p, t0 = start_recording(3 * script_seconds(script) + 30, fresh=False)   # upper bound: stopped at the end
        log = []
        try:
            await run_script(L, script, t0, log)
            await asyncio.sleep(1.0)
        finally:
            stop_recording(p, out)
            try:
                await L.write(S.H["CTRL"], b"\xa1\xff\x00")
            except Exception:
                pass
    phone_sleep()
    return log


# ----------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["snap", "record", "test", "analyze", "touch", "peek"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--roi", default=",".join(map(str, DEFAULT_ROI)))
    a = ap.parse_args()
    roi = tuple(int(v) for v in a.roi.split(","))
    x = a.args
    if a.cmd == "snap":
        print(snap(out_path(x[0] if x else None, "png")))
    elif a.cmd == "record":
        print(record(float(x[0]), out_path(x[1] if len(x) > 1 else None, "mp4")))
    elif a.cmd == "test":
        out = out_path(x[2] if len(x) > 2 else None, "mp4")
        log = asyncio.run(test(x[0], x[1], out))
        res = analyze(out, roi, log)
        with open(out[:-4] + ".json", "w") as f:
            json.dump(res, f, indent=1)
        print(json.dumps({k: v for k, v in res.items() if k != "display_pixels_per_s"}, indent=1))
    elif a.cmd == "analyze":
        events = json.load(open(x[1]))["events"] if len(x) > 1 else None
        print(json.dumps(analyze(x[0], roi, events), indent=1))
    elif a.cmd == "touch":
        steps = {"tap": "tap", "long": "long", "press": "press", "release": "release", "real": "real"}
        S.load_handles()

        async def go():
            async with S.Link(x[0]) as L:
                await run_script(L, steps[x[1]], time.monotonic(), [])
        asyncio.run(go())
    elif a.cmd == "peek":
        S.load_handles()

        async def go():
            async with S.Link(x[0]) as L:
                n = int(x[2], 0) if len(x) > 2 else 6
                print((await peek(L, int(x[1], 0), n)).hex())
        asyncio.run(go())


if __name__ == "__main__":
    sys.exit(main())
