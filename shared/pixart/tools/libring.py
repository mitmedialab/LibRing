#!/usr/bin/env python3
"""Test the LibRing service of a patched PixArt ring (SR16 or SY01: stock firmware + LibRing) from Linux.

  SR16 (stock 2.5.5): LibRing handles start at 0x48 (vendor 0x0BC0 kept), ping 'S' '6'.
  SY01 (stock 2.1.4): LibRing handles start at 0x42, ping 'S' '4'. Stage 3 at most: no time/app/flashmap/dump.

Uses ./att (raw LE ATT socket, fixed handles: BlueZ's GATT client drops these rings; make att builds it).
Handles come from <RING>/patch/build/*.json (written by build.py), defaults below.
--model SR16 / SY01 (default: SY01 for an address starting 30:33, else SR16).

  python3 libring.py diag    ADDR            # ping + flash map + state pages (read-only)
  python3 libring.py gatt    ADDR            # services + characteristics (raw discovery)
  python3 libring.py battery ADDR            # LibRing battery characteristic
  python3 libring.py acc     ADDR [SECONDS]  # stage >= 2: accelerometer stream, rate
  python3 libring.py ppg     ADDR [SECONDS]  # stage 3: PPG packets
  python3 libring.py both    ADDR [SECONDS]  # stage 3: accel + PPG together (rates, longest gaps)
  python3 libring.py app     ADDR on|off     # stage 4: the app (app/main.c) owns the screen / stops
  python3 libring.py flashmap ADDR [FILE]    # which 4 KB flash sectors hold data (saves FILE.json,
                                                  # and shows what changed if FILE.json exists)
  python3 libring.py time    ADDR            # set the ring clock to the PC's local time

Diagnostics (Control Point): write [A0, op, arg], then read 8 bytes [A0, op, ...]:
  A0 00 n  ping: 'S' '6' (SY01: '4') n^0x5A n+0x11 HX3918-ID accel-state[1]
  A0 01 0  flash layout descriptor address (ROM RAM)
  A0 01 1..6  descriptor +0x0A boot record, +0x10 bank A, +0x14 bank B, +0x18 settings,
              +0x1C ?, +0x20 table (4 bytes each, little-endian)
  A0 01 7  first word of the ROM's GATT table pointers
  A0 01 8  adv count, MTU, accel CCCD, PPG CCCD
  A0 01 9  sensor ownership / streaming flags; 10: sent counters; 11: battery mV, %, drops
  A0 01 12 connection: interval requested (bits 1:0: 1 = 7.5-10 ms, 2 = 15-30 ms; 7:2 re-requests),
           drops since the request, accel queue, accel drops, FIFO overruns
"""
import argparse
import asyncio
import glob
import json
import os
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..", "..")   # repo root (shared/pixart/tools)
MODELS = {
    "SR16": {"H": {"CTRL": 0x4A, "ACC": 0x4C, "ACC_CCCD": 0x4D, "BTN": 0x4F, "BTN_CCCD": 0x50,
                   "BATT": 0x52, "BATT_CCCD": 0x53, "PPG": 0x55, "PPG_CCCD": 0x56},
             "ping": b"S6", "build": "SR16/patch/build/sr16_libring_255_s*.json"},
    "SY01": {"H": {"CTRL": 0x44, "ACC": 0x46, "ACC_CCCD": 0x47, "BTN": 0x49, "BTN_CCCD": 0x4A,
                   "BATT": 0x4C, "BATT_CCCD": 0x4D, "PPG": 0x4F, "PPG_CCCD": 0x50},
             "ping": b"S4", "build": "SY01/patch/build/sy01_libring_214_s*.json"},
}
MODEL = "SR16"
H = dict(MODELS[MODEL]["H"])
ATT = os.path.join(HERE, "att")


def use(model):
    """Select the ring model (handles, ping reply, build reports)."""
    global MODEL
    MODEL = model
    H.clear()
    H.update(MODELS[model]["H"])


def guess_model(addr):
    return "SY01" if addr.upper().startswith("30:33") else "SR16"


def load_handles():
    js = sorted(glob.glob(os.path.join(ROOT, MODELS[MODEL]["build"])))
    if js:
        h = json.load(open(js[-1]))["build"]["gatt"]["handles"]
        H.update({k: int(v, 16) if isinstance(v, str) else v for k, v in h.items()})


class Link:
    def __init__(self, addr, mtu=185):
        self.addr, self.mtu = addr, mtu
        self.resp, self.notes = asyncio.Queue(), asyncio.Queue()

    async def __aenter__(self):
        self.p = await asyncio.create_subprocess_exec(
            ATT, self.addr, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, env={**os.environ, "ATT_MTU": str(self.mtu)})
        line = (await asyncio.wait_for(self.p.stdout.readline(), 30)).decode()
        if "connected" not in line:
            raise RuntimeError("att: " + line)
        self.task = asyncio.create_task(self._rx())
        await asyncio.sleep(1.0)          # the ring's own MTU request
        return self

    async def __aexit__(self, *exc):
        try:
            self.p.stdin.close()
            await asyncio.wait_for(self.p.wait(), 5)
        except Exception:
            self.p.kill()

    async def _rx(self):
        while True:
            line = await self.p.stdout.readline()
            if not line:
                await self.resp.put(None)
                await self.notes.put(None)
                return
            f = line.decode().split()
            if len(f) >= 3 and f[1] == "rx":
                pdu = bytes.fromhex(f[2])
                if pdu[0] == 0x1B:
                    await self.notes.put((time.monotonic(), pdu[1] | pdu[2] << 8, pdu[3:]))
                elif pdu[0] & 1 and pdu[0] != 0x1D:   # responses (odd opcodes)
                    await self.resp.put(pdu)
            elif "closed" in line.decode():
                print("link closed")

    async def _cmd(self, s, op):
        self.p.stdin.write((s + "\n").encode())
        await self.p.stdin.drain()
        r = await asyncio.wait_for(self.resp.get(), 10)
        if r is None:
            raise RuntimeError("link closed")
        if r[0] != op:
            raise RuntimeError(f"ATT error {r.hex()}")
        return r[1:]

    async def raw(self, pdu):
        """Send a raw ATT request, return the whole response PDU."""
        self.p.stdin.write(f"X 0 {pdu.hex()}\n".encode())
        await self.p.stdin.drain()
        r = await asyncio.wait_for(self.resp.get(), 10)
        if r is None:
            raise RuntimeError("link closed")
        return r

    async def write(self, h, b):
        await self._cmd(f"r {h:x} {b.hex()}", 0x13)

    async def write_cmd(self, h, b):
        """ATT write command (no response)."""
        self.p.stdin.write(f"w {h:x} {b.hex()}\n".encode())
        await self.p.stdin.drain()

    async def read(self, h):
        return await self._cmd(f"R {h:x}", 0x0B)


RW_WRITE = 0x3E     # stock RWfit service 0xA00A, write characteristic 0xB002 (kept by the patch)


def rw_frame(payload, flag=1):
    """Stock RWfit frame: AB flag len(2) crc(2) payload; CRC-16/ARC over the payload, big-endian."""
    c = 0
    for b in payload:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return bytes([0xAB, flag, len(payload) >> 8, len(payload) & 255, c >> 8, c & 255]) + payload


async def set_time(L, t=None):
    """Stock RWfit command 02 01 00: YY MM DD hh mm ss (local time, YY = year - 2000)."""
    n = t or time.localtime()
    await L.write_cmd(RW_WRITE, rw_frame(bytes([2, 1, 0, n.tm_year - 2000, n.tm_mon, n.tm_mday,
                                                 n.tm_hour, n.tm_min, n.tm_sec])))


async def cmd_app(addr, onoff):
    """Stage 4 app: on = it owns the screen (the ring wakes the display if needed) and keeps
    running after the disconnect; off = screen off. A long press on the ring also stops it.
    Retries with a short BLE scan in between (the first connection after a reboot often fails)."""
    for attempt in range(5):
        try:
            return await _app(addr, onoff)
        except Exception as ex:  # noqa: BLE001
            print(f"  connect failed ({ex}), scan + retry {attempt + 1}/5", flush=True)
            p = await asyncio.create_subprocess_exec("bluetoothctl", "--timeout", "6", "scan", "on",
                                                     stdout=asyncio.subprocess.DEVNULL,
                                                     stderr=asyncio.subprocess.DEVNULL)
            await p.wait()
    raise SystemExit("could not connect to the ring")


async def _app(addr, onoff):
    async with Link(addr) as L:
        if onoff == "on":
            await L.write(H["CTRL"], bytes([0xA2, 1, 0]))     # the patch wakes the screen if off
        else:
            await L.write(H["CTRL"], bytes([0xA2, 0, 0]))
        await asyncio.sleep(0.3)
        print("app", onoff)


# flash regions (live descriptor at RAM 0x200005ED, see NOTES "Flash space")
REGIONS = [(0x00, 0x01, "boot record (0x40), table (0x500)"), (0x01, 0x02, "settings"),
           (0x02, 0x1E, "stock user data (0x2000..0x1E000)"), (0x1E, 0x4F, "bank A"), (0x4F, 0x80, "bank B")]


async def cmd_flashmap(addr, save=None):
    """A0 18 n for the 128 sectors: bytes != 0xFF, sum16, first/last used offset."""
    import json
    rows = {}
    async with Link(addr) as L:
        for n in range(128):
            r = await diag(L, 0x18, n)
            if r[:2] != b"\xa0\x18":
                raise SystemExit(f"sector {n}: reply {r.hex()} (firmware without A0 18?)")
            rows[n] = (r[2] | r[3] << 8, r[4] | r[5] << 8, r[6] * 16, r[7] * 16 + 15)
    old = {}
    if save and os.path.exists(save + ".json"):
        old = {int(k): tuple(v) for k, v in json.load(open(save + ".json")).items()}
    print("sector  address   used B  bar (4096 B = 32 #)                 first..last   region")
    for n in range(128):
        used, s16, f, la = rows[n]
        reg = next(t for a_, b_, t in REGIONS if a_ <= n < b_)
        chg = ""
        if old:
            chg = "   CHANGED" if old.get(n) and old[n][:2] != (used, s16) else ""
        bar = "#" * (used * 32 // 4096) + ("." if used and used * 32 < 4096 * 32 // 32 else "")
        rng = f"{f:#06x}..{la:#06x}" if used else "  (erased)  "
        print(f"  {n:3d}  0x{n * 4096:05X}  {used:6d}  {bar:<33} {rng}   {reg}{chg}")
    if save:
        json.dump(rows, open(save + ".json", "w"))
        print("saved", save + ".json")


async def cmd_time(addr):
    async with Link(addr) as L:
        await set_time(L)
        await asyncio.sleep(0.5)
        await diag(L, 0, 0x37)      # a round trip: the write command went out
        print("time set to", time.strftime("%Y-%m-%d %H:%M:%S"))


async def diag(L, op, arg):
    await L.write(H["CTRL"], bytes([0xA0, op, arg]))
    return await L.read(H["CTRL"])


async def cmd_diag(addr):
    async with Link(addr) as L:
        r = await diag(L, 0, 0x37)
        ok = r[:4] == b"\xa0\x00" + MODELS[MODEL]["ping"] and r[4] == 0x37 ^ 0x5A and r[5] == 0x48
        print(f"ping  {r.hex()}  {'OK' if ok else 'UNEXPECTED'}  HX3918 id 0x{r[6]:02x}")
        names = {0: "descriptor", 1: "+0x0A boot record", 2: "+0x10 bank A", 3: "+0x14 bank B",
                 4: "+0x18 settings", 5: "+0x1C", 6: "+0x20 table", 7: "gatt ptr[0]"}
        for page in range(8):
            r = await diag(L, 1, page)
            print(f"map {page}  {r.hex()}  {names[page]:18} 0x{struct.unpack_from('<I', r, 4)[0]:08x}")
        for page in (8, 9, 10, 11, 12):
            print(f"page {page:2} {(await diag(L, 1, page)).hex()}")


async def cmd_gatt(addr):
    """Primary services + characteristics, as the ROM serves them (Read By Group Type / Type)."""
    async with Link(addr) as L:
        start = 1
        while start <= 0xFFFF:
            r = await L.raw(bytes([0x10]) + start.to_bytes(2, "little") + b"\xff\xff\x00\x28")
            if r[0] != 0x11:
                break
            for i in range(2, len(r), r[1]):
                e = r[i : i + r[1]]
                s, en = int.from_bytes(e[0:2], "little"), int.from_bytes(e[2:4], "little")
                print(f"service 0x{s:04x}-0x{en:04x} {e[4:][::-1].hex()}")
                start = en + 1
        start = 1
        while start <= 0xFFFF:
            r = await L.raw(bytes([0x08]) + start.to_bytes(2, "little") + b"\xff\xff\x03\x28")
            if r[0] != 0x09:
                break
            for i in range(2, len(r), r[1]):
                e = r[i : i + r[1]]
                h = int.from_bytes(e[0:2], "little")
                print(f"  char 0x{h:04x} props 0x{e[2]:02x} value 0x{int.from_bytes(e[3:5], 'little'):04x} "
                      f"{e[5:][::-1].hex()}")
                start = h + 1


async def cmd_battery(addr):
    async with Link(addr) as L:
        b = await L.read(H["BATT"])
        reading = b[0] << 8 | b[1]
        print(f"{b.hex()}  reading {reading} (~{reading * 4150 // 323} mV)  charging {b[2]}  "
              f"format {b[3]}  {b[4]} %")


async def stream(addr, secs, h_val, h_cccd, show):
    async with Link(addr) as L:
        await L.write(h_cccd, b"\x01\x00")
        t0, n, last = time.monotonic(), 0, None
        try:
            while time.monotonic() - t0 < secs:
                try:
                    item = await asyncio.wait_for(L.notes.get(), 1.0)
                except asyncio.TimeoutError:
                    continue
                if item is None:
                    break
                t, h, d = item
                if h == h_val:
                    n += 1
                    if n <= 5 or n % 50 == 0:
                        print(f"{t - t0:7.3f} {show(d)}")
                    last = t
        finally:
            await L.write(h_cccd, b"\x00\x00")
        dt = (last - t0) if last else 0
        print(f"{n} notifications in {dt:.1f} s ({n / dt if dt else 0:.1f} /s)")


async def stream_both(addr, secs):
    names = {H["ACC"]: "acc", H["PPG"]: "ppg"}
    times = {h: [] for h in names}
    async with Link(addr) as L:
        for h in (H["ACC_CCCD"], H["PPG_CCCD"]):
            await L.write(h, b"\x01\x00")
        t0 = time.monotonic()
        try:
            while time.monotonic() - t0 < secs:
                try:
                    item = await asyncio.wait_for(L.notes.get(), 1.0)
                except asyncio.TimeoutError:
                    continue
                if item is None:
                    print("link closed")
                    break
                if item[1] in times:
                    times[item[1]].append(item[0])
        finally:
            for h in (H["ACC_CCCD"], H["PPG_CCCD"]):
                try:
                    await L.write(h, b"\x00\x00")
                except Exception:
                    pass
    for h, ts in times.items():
        if len(ts) < 2:
            print(f"{names[h]}: {len(ts)} notifications")
            continue
        gaps = sorted(b - a for a, b in zip(ts, ts[1:]))
        print(f"{names[h]}: {len(ts)} in {ts[-1] - ts[0]:.1f} s = {(len(ts) - 1) / (ts[-1] - ts[0]):.1f} /s, "
              f"gaps median {gaps[len(gaps) // 2] * 1000:.0f} ms, max {gaps[-1] * 1000:.0f} ms")


def show_acc(d):
    x, y, z = struct.unpack(">hhh", d[:6])
    return f"acc x {x:6} y {y:6} z {z:6}  range {d[6]} rssi {d[7]}"


def show_ppg(d):
    if os.environ.get("PPG_SAMPLES") and len(d) > 35:
        out = []
        for k in range(d[1]):
            r = int.from_bytes(d[35 + 3 * k : 38 + 3 * k], "little")
            v = r & 0x1FFFFF
            v -= 0x200000 if v & 0x100000 else 0
            out.append(f"{(r >> 21) & 3}:{v}")
        return f"seq {d[0]:3} n {d[1]:2} mode {d[19]} | " + " ".join(out)
    return f"ppg seq {d[0]:3} n {d[1]:2} fifo {d[2]:2} led {d[3]} rate {int.from_bytes(d[16:18], 'little') / 100} Hz len {len(d)}"


REGION_BASE = {0: 0x00000000, 1: 0x20000000, 2: 0x10000000, 3: 0x40000000}   # bulk read regions (A4)


async def bulk(L, addr, n):
    """Read n bytes from ROM (0x0..0xFFFF), RAM (0x20000000..) or mapped flash (0x10000000..) with
    the Control Point bulk read [A4, a, b] (64-byte aligned blocks, up to 128 B per read)."""
    reg = 3 if addr >= 0x40000000 else 1 if addr >= 0x20000000 else 2 if addr >= 0x10000000 else 0
    out = b""
    a0 = addr - REGION_BASE[reg]
    off = a0 & ~63
    while off < a0 + n:
        u = off >> 6
        await L.write(H["CTRL"], bytes([0xA4, reg << 5 | (u >> 8) & 0x1F, u & 0xFF]))
        r = await L.read(H["CTRL"])
        if not r:
            break
        out += r
        off += len(r)
    skip = a0 - (a0 & ~63)
    return out[skip:skip + n]


async def cmd_dump(addr, start, n, path):
    import time
    t = time.time()
    async with Link(addr) as L:
        data = await bulk(L, start, n)
    open(path, "wb").write(data)
    print(f"{len(data)} B from {start:#x} in {time.time() - t:.1f} s -> {path}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["diag", "gatt", "battery", "acc", "ppg", "both", "time", "app", "flashmap", "dump"])
    ap.add_argument("addr")
    ap.add_argument("seconds", nargs="?", default="10", help="SECONDS, or on|off for app, or START for dump")
    ap.add_argument("extra", nargs="*", help="dump: LENGTH FILE")
    ap.add_argument("--model", choices=sorted(MODELS), help="ring model (default: from the address)")
    a = ap.parse_args()
    use(a.model or guess_model(a.addr))
    load_handles()
    if a.cmd == "diag":
        asyncio.run(cmd_diag(a.addr))
    elif a.cmd == "gatt":
        asyncio.run(cmd_gatt(a.addr))
    elif a.cmd == "battery":
        asyncio.run(cmd_battery(a.addr))
    elif a.cmd == "both":
        asyncio.run(stream_both(a.addr, float(a.seconds)))
    elif a.cmd == "flashmap":
        asyncio.run(cmd_flashmap(a.addr, None if a.seconds == "10" else a.seconds))
    elif a.cmd == "dump":
        asyncio.run(cmd_dump(a.addr, int(a.seconds, 0), int(a.extra[0], 0), a.extra[1]))
    elif a.cmd == "app":
        asyncio.run(cmd_app(a.addr, a.seconds))
    elif a.cmd == "time":
        asyncio.run(cmd_time(a.addr))
    elif a.cmd == "acc":
        asyncio.run(stream(a.addr, float(a.seconds), H["ACC"], H["ACC_CCCD"], show_acc))
    else:
        asyncio.run(stream(a.addr, float(a.seconds), H["PPG"], H["PPG_CCCD"], show_ppg))


if __name__ == "__main__":
    sys.exit(main())
