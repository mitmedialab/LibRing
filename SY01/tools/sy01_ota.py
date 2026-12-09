#!/usr/bin/env python3
"""SY01 (PixArt PAR2860) BLE OTA flasher, protocol from the RWFit app (d7/b.java).

All traffic is on service FF00, characteristic FF01 (write with response; replies
by notification, or by reading FF01). Little-endian integers.

  python3 sy01_ota.py check  image.bin            # offline: sanity-check an image
  python3 sy01_ota.py scan                        # list SY01 / LibRing rings
  python3 sy01_ota.py services ADDR               # connect, list GATT, disconnect
  python3 sy01_ota.py info ADDR                   # 10 + 23: read the boot record (no write)
  python3 sy01_ota.py flash  image.bin ADDR --yes # LIVE: write the image (risky)

Flow (app): 27 INIT_NEW(size) -> reply 0E .. 27 .. (object size, chunk, PRN)
            25 OBJECT_CREATE(offset, object size) -> reply 25
            PRN data chunks -> reply 17 sum16 (running byte sum) ... repeat
            18 UPGRADE(size, sum16, version[10]) -> reply 18 -> 22 00 MCU_RESET
  (17-byte UPGRADE per the PixArt SDK struct cmd_fw_upgrade; ROM pxi_code_update
   stores version[:5] in the boot record, read back by 0x23: 5 non-zero bytes.
   Learned from @yuxiangcheng2002's pxi_flash.py, live-verified on 30330200.)

Firmware side (stock 2.1.4 disassembly, handler 0x1000C068 / ota_rx 0x1001B26C):
- INIT reply only by READ of FF01: 0E 10 27 00 01 objs:u16 sum:u16 objsize:u32 chunk:u16 prn:u16 01
- 25 is acked by notify at once, the sector erase runs later in the main loop:
  wait a bit before data, or data gets parsed as commands.
- More than PRN packets in flight fills the ring's queue = permanent hang. Packets
  longer than `chunk` are dropped silently.
- Offsets/sizes are NOT checked by the ring: an oversized image erases whatever
  follows the inactive bank (user data, settings, boot record).
- 18 is notified even on failure: READ FF01 must give 0E 02 18 00 before reset.
- The ROM (0x4A7B) does the bank switch; no image check in the app firmware.
"""
import argparse, asyncio, struct, sys, time

SVC = "0000ff00-0000-1000-8000-00805f9b34fb"
CHR = "0000ff01-0000-1000-8000-00805f9b34fb"
EVT_COMPLETE, INIT_NEW, OBJ_CREATE, WRITE, UPGRADE, RESET = 0x0E, 0x27, 0x25, 0x17, 0x18, 0x22
FLASH_BASE = 0x10000000
# Real bank size unknown on PR07V21 (30330200: banks 0x1E000 / 0x4F000, stride 0x31000,
# and its stock 2.5.9 image is 0x2E3AC). Default: 0x2F000, the LibRing patch limit
# (patch/build.py MAX_IMAGE_END), below that proven size + 1 sector. Override with --max-size.
BANK_MAX = 0x2F000
ERASE_WAIT = 0.3


def sum16(b):
    return sum(b) & 0xFFFF


def check_image(fw):
    """Refuse anything that does not look like a PAR2860 app image linked at 0x10000000."""
    errs = []
    sp, reset = struct.unpack_from("<II", fw, 0)
    if not 0x20000000 < sp <= 0x20010000:
        errs.append(f"initial SP 0x{sp:08x} not in RAM")
    if not (FLASH_BASE <= reset < FLASH_BASE + len(fw) and reset & 1):
        errs.append(f"reset vector 0x{reset:08x} not a Thumb address inside the image")
    if len(fw) > BANK_MAX:
        errs.append(f"size {len(fw)} > bank size {BANK_MAX}")
    return sp, reset, errs


def cmd_check(path):
    fw = open(path, "rb").read()
    sp, reset, errs = check_image(fw)
    print(f"{path}: {len(fw)} B, sum16 0x{sum16(fw):04x}, SP 0x{sp:08x}, reset 0x{reset:08x}")
    for e in errs:
        print("  ERROR:", e)
    return not errs


async def find(addr=None, timeout=20):
    from bleak import BleakScanner
    if addr:
        d = await BleakScanner.find_device_by_address(addr, timeout=timeout)
        if not d:
            sys.exit(f"{addr} not found (is a phone connected to it?)")
        return d
    found = {}
    def cb(d, ad):
        n = ad.local_name or d.name or ""
        if n.startswith(("SY01", "LibRing")):
            found[d.address] = (n, ad.rssi)
    async with BleakScanner(cb):
        await asyncio.sleep(timeout)
    for a, (n, r) in sorted(found.items(), key=lambda x: -x[1][1]):
        print(a, n, r)


async def cmd_services(addr):
    from bleak import BleakClient
    d = await find(addr)
    async with BleakClient(d, timeout=30) as c:
        print("connected, MTU", c.mtu_size)
        for s in c.services:
            print("S", s.uuid)
            for ch in s.characteristics:
                print("   C", ch.uuid, ch.handle, ",".join(ch.properties))


class AttLink:
    """Raw LE ATT socket via ./att (BlueZ's GATT client drops this ring after ~2 s).
    Handles are fixed in the stock GATT table: FF01 value 0x36, CCCD 0x37."""
    H, CCCD = 0x36, 0x37

    def __init__(self, addr, mtu=185, verbose=False):
        self.addr, self.mtu, self.v = addr, mtu, verbose
        self.notes, self.resp = asyncio.Queue(), asyncio.Queue()
        self.closed = False

    async def __aenter__(self):
        import os
        exe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "att")
        self.p = await asyncio.create_subprocess_exec(
            exe, self.addr, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            env={**os.environ, "ATT_MTU": str(self.mtu)})
        line = (await asyncio.wait_for(self.p.stdout.readline(), 30)).decode()
        if "connected" not in line:
            raise RuntimeError("att: " + line)
        self.task = asyncio.create_task(self._rx())
        await asyncio.sleep(1.0)            # let the ring's MTU request / ANCS probing pass
        await self._cmd(f"r {self.CCCD:x} 0100")
        await self._wait_resp(0x13)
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
                self.closed = True
                await self.resp.put(None); await self.notes.put(None)
                return
            f = line.decode().split()
            if len(f) < 3 or f[1] != "rx":
                if "closed" in line.decode():
                    print("  link closed")
                continue
            pdu = bytes.fromhex(f[2])
            if pdu[0] == 0x1B and pdu[1:3] == self.H.to_bytes(2, "little"):
                if self.v:
                    print("  < notify", pdu[3:].hex())
                await self.notes.put(pdu[3:])
            elif pdu[0] in (0x13, 0x0B, 0x01):
                await self.resp.put(pdu)

    async def _cmd(self, s):
        if self.closed:
            raise RuntimeError("link closed")
        self.p.stdin.write((s + "\n").encode())
        await self.p.stdin.drain()

    async def _wait_resp(self, op, timeout=10):
        r = await asyncio.wait_for(self.resp.get(), timeout)
        if r is None:
            raise RuntimeError("link closed")
        if r[0] != op:
            raise RuntimeError(f"ATT error/unexpected {r.hex()}")
        return r

    async def write(self, b):
        if self.v:
            print("  >", b[:24].hex(), "..." if len(b) > 24 else "")
        await self._cmd(f"r {self.H:x} {b.hex()}")
        await self._wait_resp(0x13)

    async def write_cmd(self, b):
        """ATT write command (no response): data chunks with --fast."""
        await self._cmd(f"w {self.H:x} {b.hex()}")

    async def read(self):
        await self._cmd(f"R {self.H:x}")
        r = await self._wait_resp(0x0B)
        if self.v:
            print("  < read", r[1:].hex())
        return r[1:]

    async def notify(self, want, timeout=15.0):
        t_end = time.monotonic() + timeout
        while True:
            r = await asyncio.wait_for(self.notes.get(), max(t_end - time.monotonic(), 0.01))
            if r is None:
                raise RuntimeError("link closed")
            if r and r[0] == want:
                return r
            print("  ignored notify", r.hex())


class Ota:
    def __init__(self, client, verbose=False):
        self.c, self.v = client, verbose
        self.q = asyncio.Queue()

    def on_notify(self, _, data):
        if self.v:
            print("  <", bytes(data).hex())
        self.q.put_nowait(bytes(data))

    async def send(self, b):
        if self.v:
            print("  >", b[:24].hex(), "..." if len(b) > 24 else "")
        await self.c.write_gatt_char(CHR, b, response=True)

    async def reply(self, want, timeout=15.0, read_after=1.0):
        """Wait for a reply whose first byte (or byte 2 for EVT_COMPLETE) is `want`.
        The app reads FF01 1 s after INIT_NEW, so fall back to a read."""
        t_end = time.monotonic() + timeout
        did_read = False
        while time.monotonic() < t_end:
            wait = min(read_after, t_end - time.monotonic()) if not did_read else t_end - time.monotonic()
            try:
                r = await asyncio.wait_for(self.q.get(), max(wait, 0.05))
            except asyncio.TimeoutError:
                if not did_read:
                    did_read = True
                    r = bytes(await self.c.read_gatt_char(CHR))
                    if self.v:
                        print("  < (read)", r.hex())
                else:
                    break
            if r and (r[0] == want or (r[0] == EVT_COMPLETE and len(r) > 2 and r[2] == want)):
                return r
            print("  ignored reply", r.hex())
        raise RuntimeError(f"no reply 0x{want:02x} within {timeout} s")


async def cmd_info(addr):
    async with AttLink(addr) as L:
        await L.write(bytes([0x10]))
        print("10 ->", (await L.read()).hex())
        await L.write(bytes([0x23]))
        await asyncio.sleep(0.3)
        r = await L.read()
        await L.write(bytes([0x28]))                 # disarm, like pxi_flash.py
        print("23 ->", r.hex())
        if len(r) >= 11 and r[0] == EVT_COMPLETE and r[2] == 0x23:
            print(f"   version tag {r[4:9]!r}  sum16 0x{struct.unpack_from('<H', r, 9)[0]:04x}")


async def cmd_flash(path, addr, verbose, ver, fast=False):
    fw = open(path, "rb").read()
    sp, reset, errs = check_image(fw)
    if errs:
        sys.exit("refusing: " + "; ".join(errs))
    t0 = time.monotonic()
    async with AttLink(addr, verbose=verbose) as L:
        await L.write(bytes([INIT_NEW]) + struct.pack("<I", len(fw)))
        await asyncio.sleep(1.0)            # like the app: read the reply 1 s later
        r = await L.read()
        if len(r) < 18 or r[0] != EVT_COMPLETE or r[2] != INIT_NEW or r[3] != 0:
            sys.exit(f"bad INIT reply {r.hex()}; stopping before any data")
        done_objs, saved_sum = struct.unpack_from("<HH", r, 5)
        obj_size = struct.unpack_from("<I", r, 9)[0]
        chunk, prn = struct.unpack_from("<HH", r, 13)
        print(f"init: object {obj_size} B, chunk {chunk} B, PRN {prn}, raw {r.hex()}")
        if not (0 < chunk <= L.mtu - 3 and 0 < prn and obj_size == 0x1000
                and done_objs == 0 and saved_sum == 0 and r[4] == 1 and r[17] == 1):
            await L.write(bytes([0x28]))
            sys.exit("unexpected INIT parameters; disarmed, no data sent")
        off, s, t0 = 0, 0, time.monotonic()
        while off < len(fw):
            await L.write(bytes([OBJ_CREATE]) + struct.pack("<II", off, obj_size))
            await L.notify(OBJ_CREATE)
            await asyncio.sleep(ERASE_WAIT)     # the erase runs after the ack
            obj_end = min(off + obj_size, len(fw))
            while off < obj_end:
                for _ in range(prn):
                    if off >= obj_end:
                        break
                    part = fw[off:min(off + chunk, obj_end)]
                    await (L.write_cmd(part) if fast else L.write(part))   # the ring's ack (17) still paces
                    s = (s + sum(part)) & 0xFFFF
                    off += len(part)
                r = await L.notify(WRITE)
                got = struct.unpack_from("<H", r, 1)[0]
                if got != s:
                    sys.exit(f"checksum mismatch at {off}: ring 0x{got:04x}, us 0x{s:04x} (not committed)")
            print(f"  {off}/{len(fw)} ({100 * off // len(fw)} %) {time.monotonic() - t0:.0f} s", flush=True)
        assert s == sum16(fw)
        cmd = struct.pack("<BIH10s", UPGRADE, len(fw), s, ver)
        print("commit", cmd.hex())
        await L.write(cmd)
        r = await L.notify(UPGRADE, timeout=30)
        await asyncio.sleep(0.3)
        st = await L.read()
        print("upgrade notify", r.hex(), "status", st.hex())
        if st[:4] != bytes([EVT_COMPLETE, 2, UPGRADE, 0]):
            sys.exit("UPGRADE not confirmed; NOT resetting. Old firmware still active.")
        print("UPGRADE accepted -> reset")
        try:
            await L._cmd("w 36 2200")           # write command: the ring may reset at once
            await asyncio.sleep(1.0)
        except Exception as e:
            print("  (reset:", e, ")")
    print(f"done in {time.monotonic() - t0:.0f} s")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["check", "scan", "services", "info", "flash"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--yes", action="store_true", help="required for flash")
    ap.add_argument("--ver", help="5-char version tag stored in the boot record, e.g. 2.1.4")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--fast", action="store_true", help="data chunks as write commands (no write response)")
    ap.add_argument("--max-size", type=lambda x: int(x, 0), help="bank size limit (default 0x2F000)")
    a = ap.parse_args()
    if a.max_size:
        globals()["BANK_MAX"] = a.max_size
    if a.cmd == "check":
        sys.exit(0 if cmd_check(a.args[0]) else 1)
    if a.cmd == "scan":
        asyncio.run(find(None))
    elif a.cmd == "info":
        asyncio.run(cmd_info(a.args[0]))
    elif a.cmd == "services":
        asyncio.run(cmd_services(a.args[0]))
    elif a.cmd == "flash":
        if not a.yes:
            sys.exit("refusing to flash without --yes")
        if not cmd_check(a.args[0]):
            sys.exit(1)
        ver = (a.ver or "").encode()
        if len(ver) != 5 or 0 in ver:
            sys.exit("--ver must be exactly 5 non-NUL characters (e.g. 2.1.4)")
        asyncio.run(cmd_flash(a.args[0], a.args[1], a.verbose, ver + bytes(5), a.fast))


if __name__ == "__main__":
    main()
