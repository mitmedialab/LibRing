#!/usr/bin/env python3
"""Offline verification of the SR16 2.5.5 LibRing patch (called by build.py).

The gates are in ../../shared/pixart/patch/emu.py (shared with the SY01); this file sets the SR16 stock
addresses (re-resolved for 2.5.5: ../re/address_map.md, ../tools/verify_map.py) and adds the
SR16-only gates: display (stage 4 app) and button (touch, RAM peek, flash map, bulk read).
Test buffers live in an extra RAM window (0x20010000) because the SR16's stack reaches up to
0x20007DB8.

    python3 verify.py [--stage=N] [--no-mutations] [-v]
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import build as B

MAIN = 0x1001C14C

# SR16 2.5.5 RAM (sr16_patch255.c)
BLE_CONN, SR_LEN, REP_TBL_PTR = 0x2000202D, 0x20002032, 0x20002034
CONN_RETRY = 15                     # CONN_RETRY_DROPS in the patch
SR_MAX, SR_GUARD = 26, 0x2000207C   # scan response buffer 0x20002062: 26 B, then a stock struct
BATT_PCT, BATT_MV, BATT_CHG = 0x200021CF, 0x200021D0, 0x200022D4  # charge state (0x200022E2 = screen on)
ACC_STATE, ACC_CTX = 0x20002430, 0x200025E0
ACC_IDLE = 0x0B              # ACC_STATE idle counter field (2.5.9 layout)
HX_ID, HX_MODE_CACHE, PXI_CFG, DEV_NAME = 0x200024BB, 0x200024D7, 0x20002544, 0x20004EF2
ACC_TIMER = struct.unpack_from("<I", B.STOCK_PATH.read_bytes(), 0x2C838)[0]   # *(0x1002C838)
APP_CB_PTR = 0x20002038      # [2.1.4: 0x20002030] app callback the event handler calls
# SR16 2.5.5 stock functions (2.1.4 address in the comment)
F_EVENT = 0x1000ABF4         # [0x1000C068] app event callback
F_GATT_REG = 0x1001EAAC      # [0x1001D3AC]
F_GATT_PARSE, F_GATT_PARSE_STOP = 0x10014088, 0x100140AA   # [0x10013538, 0x1001355A]
F_ADV_START, F_ADV_PARAMS, F_ADV_ENABLE = 0x10013E10, 0x1001E7FC, 0x1001E8A8  # [0x10013328 0x1001D120 0x1001D1CC]
F_ACC_FIFO = 0x100054C4      # [0x100081D8] SC7A20 FIFO reader (x, y, z columns)
F_ACC_I2C_RD, F_ACC_I2C_WR = 0x10005096, 0x100050A8   # [0x10007D4C, 0x10007D7C]
F_OTA_RX, F_OTA_FF03, F_OTA_ST1, F_OTA_ST2 = 0x1001C780, 0x1001CA3C, 0x1001CA30, 0x1001CA8C  # [0x1001B26C 0x1001B514 0x1001B508 0x1001B564]
S_BOOT_CALLEE, S_LOOP_CALLEE, S_DISC_CALLEE, S_CCCD_CALLEE = 0x1001DAB4, 0x1000D234, 0x1001FC24, 0x10020420
S_ACC_TICK_CALLEE, S_HX_TICK_CALLEE = 0x10005280, 0x100186D0
S_GET_ADDR, S_SET_ADV, S_READ_RSP, S_ATT_READ, S_ATT_WRITE = 0x1001E8FC, 0x1001E7EC, 0x1001ECB4, 0x1000A8C4, 0x100204E4
S_GET_MTU, S_NOTIFY, S_ACC_MODE = 0x1001B35C, 0x1001416C, 0x10003498
S_T_CREATE, S_T_START, S_T_STOP = 0x10011250, 0x100112E0, 0x1001137C
S_HX_W, S_HX_R, S_HX_INIT, S_HX_MODE, S_DELAY, S_CONN = 0x100037A4, 0x10003756, 0x1001681A, 0x100184B8, 0x1001E274, 0x1001EA1C
S_GPIO_READ = 0x100164D8      # (pin) -> 0/1; touch button = GPIO 10
S_TOUCH_IRQ = 0x1002AFF4      # GPIO 10 callback (stubbed: counted)
S_CHARGER = 0x1001F6DC        # charger detector (stubbed: sim["charger"])
LIB = 0x48                   # first LibRing handle (0x0BC0 kept at 0x42-0x47)
# test buffers: an extra RAM window (not on the ring), stack just below the real top
TEST = 0x20010000
S_REP = TEST + 0x000         # CCCD table copy (ROM RAM in the real ring)
S_MSG = TEST + 0x100         # event messages
S_DATA = TEST + 0x180        # write data
S_COLS = TEST + 0x200        # accel X/Y/Z columns (3 x 64 B)
S_LAYOUT = TEST + 0x300      # flash layout descriptor
S_SP = 0x20007DB0            # initial SP is 0x20007DB8
ADDR7 = bytes([0x00, 0xA2, 0xB7, 0x00, 0x00, 0x00, 0x38])   # 38:00:00:00:B7:A2 (the SR16)
NAME = b"LibRing_SR16_7A2"
PING = b"S6"                        # diagnostics ping reply
ACC_TICKS = 655                     # ACC_TICKS_FAST in the patch (20 ms)
HAS_TOUCH = True
SR_UUID128 = False
STOCK_NOTIFY_NO_CCCD = (0x3E, 0x44)   # stock B002 / 0BC1 notify without a CCCD

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "shared" / "pixart" / "patch"))
import emu  # noqa: E402

emu.setup(globals())
from emu import *  # noqa: E402,F401,F403  (emulator + helpers, for the SR16 gates below)


def gate_button(img: bytes) -> dict:
    """Touch button (GPIO 10) as the SR08: read = level; stage 2+: 1-byte notify on each change."""
    e, sim = make_sim(img)
    g = parse_gatt(img)
    slot = next(i for i, r in enumerate(g["rep"]) if r[1] == 0x553D)
    cccd = g["rep"][slot][3]
    main_step(e, 2)
    check(not sim["notify"], "button notified without a subscription")
    sim["btn"] = 1
    main_step(e, 2)
    check(not sim["notify"], "button notified without a subscription (pressed)")
    sim["btn"] = 0
    main_step(e, 2)
    ev_cccd(e, cccd, 1)
    if emu.STAGE < 2:
        return {"stage": emu.STAGE, "notify": "off (no main loop hook)"}
    got = []
    for lvl in (1, 1, 0, 1, 0):
        sim["btn"] = lvl
        n = len(sim["notify"])
        main_step(e)
        got.append([d for _s, d in sim["notify"][n:]])
    want = [[b"\x01"], [], [b"\x00"], [b"\x01"], [b"\x00"]]
    check(got == want, f"button notifications {got} != {want}")
    check(all(s_ == slot for s_, _d in sim["notify"]), "button notified on another slot")
    # simulated touch (Control Point A1): IRQ callback once per press, notify both edges
    ctrl_h = next(vh for dh, p, vh, u in g["chars"] if u == B.UUID_CTRL)
    got = []
    for cmd in (b"\xa1\x01\x00", b"\xa1\x01\x00", b"\xa1\x00\x00", b"\xa1\x01\x00", b"\xa1\xff\x00"):
        k, irq = len(sim["notify"]), sim["touch_irq"]
        ev_write(e, 0x686A, ctrl_h, cmd)
        main_step(e)
        got.append((sim["touch_irq"] - irq, [d for _s, d in sim["notify"][k:]]))
    want = [(1, [b"\x01"]), (0, []), (0, [b"\x00"]), (1, [b"\x01"]), (0, [b"\x00"])]
    check(got == want, f"simulated touch {got} != {want}")
    ev_write(e, 0x686A, ctrl_h, b"\xa1\x01\x00")
    main_step(e)
    e.site(B.H_DISC, label="disconnect")
    check(e.st("sim_touch") == 0, "simulated touch kept after a disconnect")
    # RAM peek: A0 op arg -> 6 bytes at 0x20000000 + (op-2)*0x600 + arg*6
    for op, arg in ((2, 0), (3, 0x45), (22, 0x10)):
        a = 0x20000000 + (op - 2) * 0x600 + arg * 6
        ev_write(e, 0x686A, ctrl_h, bytes([0xA0, op, arg]))
        ev_read(e, 0x686A, ctrl_h)
        check(sim["read_rsp"][-1] == bytes([0xA0, op]) + e.rd(a, 6), f"peek {a:#x}: {sim['read_rsp'][-1].hex()}")
    ev_write(e, 0x686A, ctrl_h, b"\xa0\x17\xff")
    ev_read(e, 0x686A, ctrl_h)
    check(sim["read_rsp"][-1] == b"\xa0\x17" + bytes(6), "peek past the end of RAM")
    # flash sector summary (A0 18 n): ROM flash_read stubbed with a fake 512 KB flash
    flash = bytearray(b"\xff" * 0x80000)
    flash[0x3010:0x3013] = b"\x01\x02\x03"
    flash[0x3FF0] = 0x00
    reads = []

    def rom_read(e: Emu) -> None:
        a_, n_, b_ = e.arg(0), e.arg(1), e.arg(2)
        reads.append((a_, n_))
        e.mu.mem_write(b_, bytes(flash[a_:a_ + n_]))
    e.stubs[0x5358] = rom_read
    for sec, want in ((2, (0, 0xFF * 4096, 0, 0)), (3, (4, (0xFF * 4092 + 6) & 0xFFFF, 1, 0xFF))):
        ev_write(e, 0x686A, ctrl_h, bytes([0xA0, 0x18, sec]))
        ev_read(e, 0x686A, ctrl_h)
        r = sim["read_rsp"][-1]
        got = (r[2] | r[3] << 8, r[4] | r[5] << 8, r[6], r[7])
        check(r[:2] == b"\xa0\x18" and got == (want[0], want[1] & 0xFFFF, want[2], want[3]),
              f"flash sector {sec}: {got} != {want}")
    check(all(n_ == 64 and 0x2000 <= a_ < 0x4000 for a_, n_ in reads) and len(reads) == 128,
          f"flash reads {reads[:3]} ({len(reads)})")
    # bulk read [A4, a, b] + read: 64-byte units, regions ROM / RAM / flash, MTU and region end
    e.mu.mem_write(0x20000100, bytes(range(128)))
    try:
        e.mu.mem_map(0x40030000, 0x1000)        # modem registers (peripheral region 3)
    except Exception:
        pass
    e.mu.mem_write(0x40030000, bytes(range(255, 127, -1)))
    mtu0 = sim["mtu"]
    for mtu, a_, b_, addr, n_ in ((185, 0x20, 0x04, 0x20000100, 128), (23, 0x20, 0x04, 0x20000100, 22),
                                  (185, 0x21, 0xFF, 0x20007FC0, 64), (185, 0x22, 0x00, None, 0),
                                  (185, 0x00, 0x00, 0x0, 128), (185, 0x40, 0x01, BASE + 0x40, 128),
                                  (185, 0x1F, 0xFF, None, 0),
                                  (185, 0x6C, 0x00, 0x40030000, 128), (185, 0x70, 0x00, None, 0)):
        sim["mtu"] = mtu
        ev_write(e, 0x686A, ctrl_h, bytes([0xA4, a_, b_]))
        ev_read(e, 0x686A, ctrl_h)
        r = sim["read_rsp"][-1]
        want = e.rd(addr, n_) if n_ else b""
        check(r == want, f"bulk read {a_:#x} {b_:#x} mtu {mtu}: {len(r)} B {r[:8].hex()} != {len(want)} B")
    sim["mtu"] = mtu0
    ev_write(e, 0x686A, ctrl_h, b"\xa0\x00\x5a")
    ev_read(e, 0x686A, ctrl_h)
    check(sim["read_rsp"][-1][:2] == b"\xa0\x00", f"diag after a bulk read: {sim['read_rsp'][-1].hex()}")
    check(not e.sec47, f"button ran code at >= 0x2F000 (sector 47): {[hex(a) for a in e.sec47]}")
    return {"edges": 4, "simulated": 5, "peeks": 4, "flash_sectors": 2}


def gate_display(img: bytes) -> dict:
    """Stage 4: the display IRQ hook calls the stock refresh unless the app owns the screen
    (Control Point A2). App on: it draws into its own buffer (never the stock framebuffer), each call
    lights exactly one cell's dots with the on-time of their grey level (decoded at pin level, both
    stock orientations), the stock idle count is capped (no screen timeout), and a long press gives
    the screen back. App off / disconnect: blank, then the stock timeout path; reboot: off."""
    if emu.STAGE < 4:
        return {"stage": emu.STAGE, "app": "off"}
    e, sim = make_sim(img)
    g = parse_gatt(img)
    ctrl_h = next(vh for dh, p, vh, u in g["chars"] if u == B.UUID_CTRL)
    SCR, IDLE, FLAG, PAGE = B.APP_ADDR + 16, 0x200021F8, 0x200021E0, 0x200021E3
    pins = e.rd(0x1002B6BF, 350)
    where = {(pins[2 * k], pins[2 * k + 1]): (k // 35, k % 35 // 5, k % 5) for k in range(175)}
    check(len(where) == 175, "LED pin pairs not unique")
    n = {"stock": 0, "idle": 0}
    ops: list[tuple] = []
    e.stubs[0x1001A660] = lambda e: n.__setitem__("stock", n["stock"] + 1)
    e.stubs[0x1001A258] = lambda e: n.__setitem__("idle", n["idle"] + 1)
    e.stubs[0x10016504] = lambda e: ops.append(("set", e.arg(0), e.arg(1)))
    e.stubs[0x10016360] = lambda e: ops.append(("rel", e.arg(0), e.arg(1), e.arg(2)))
    e.stubs[0x1001E27C] = lambda e: ops.append(("delay", e.arg(0)))

    def lit(mirrored: bool) -> list[tuple[int, int, int, int]]:
        out = []
        check(len(ops) % 6 == 0, f"LED op sequence {ops[:8]}")
        for k in range(0, len(ops), 6):
            o = ops[k:k + 6]
            an, ca, t = o[0][1], o[1][1], o[2][1]
            check(o[0] == ("set", an, 1) and o[1] == ("set", ca, 0) and o[2][0] == "delay"
                  and o[3] == ("set", ca, 1) and o[4] == ("rel", an, 1, 0) and o[5] == ("rel", ca, 1, 0),
                  f"LED op sequence {o}")
            cell, row, col = where[(an, ca)]
            if mirrored:
                cell, row, col = 4 - cell, 6 - row, 4 - col
            out.append((cell, row, col, t))
        return sorted(out)

    # app on while the screen is off: one stock long-press event from the main loop; screen on: none
    press: list[int] = []
    e.stubs[0x1001D9A0] = lambda e: press.append(e.arg(0))
    for scr_on, want in ((0, [1]), (1, [])):
        del press[:]
        e.mu.mem_write(0x200022E2, bytes([scr_on]))
        ev_write(e, 0x686A, ctrl_h, b"\xa2\x01\x00")
        main_step(e, 3)
        check(press == want, f"screen {'on' if scr_on else 'off'}: press events {press} != {want}")
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x00\x00")
    e.mu.mem_write(B.APP_ADDR, bytes(4))
    e.sec47.clear()
    e.mu.mem_write(IDLE, struct.pack("<H", 4))
    e.site(B.H_DISPLAY, allowed=[], label="display (app off)")
    check(n["stock"] == 1 and not ops, f"app off: stock refresh {n['stock']}, leds {len(ops)}")
    check(struct.unpack("<H", e.rd(IDLE, 2))[0] == 4, "app off touched the idle count")
    check(not e.sec47, f"display (app off) ran code at >= 0x2F000: {[hex(a) for a in e.sec47]}")
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x01\x00")
    seen, times = set(), {}
    for i in range(5 * 300):                        # 300 frames: text (~240), then the grey ramp
        mirrored = (i // 5) % 3 == 2
        e.mu.mem_write(FLAG, bytes([0 if mirrored else 1]))
        e.mu.mem_write(PAGE, bytes([3]))
        e.mu.mem_write(IDLE, struct.pack("<H", 9 if i % 7 == 0 else 2))
        del ops[:]
        e.site(B.H_DISPLAY, allowed=[(IDLE, IDLE + 2)], label="display (app on)")
        raw = e.rd(SCR, 88)
        scr = bytes(raw[k >> 1] >> ((k & 1) * 4) & 15 for k in range(175))
        cell = i % 5
        got = lit(mirrored)
        want_dots = sorted((cell, r, c) for r in range(7) for c in range(5) if scr[r * 25 + cell * 5 + c] & 15)
        check([d[:3] for d in got] == want_dots, f"call {i}: lit {got[:3]} != app screen {want_dots[:3]}")
        for cl, r, c, t in got:
            lvl = scr[r * 25 + cl * 5 + c] & 15
            check(times.setdefault(lvl, t) == t, f"level {lvl}: on-time {t} != {times[lvl]}")
            seen.add((cl, r, c))
        idle = struct.unpack("<H", e.rd(IDLE, 2))[0]
        check(idle == (3 if i % 7 == 0 else 2), f"call {i}: idle count {idle}")
    lv = sorted(times)
    check(lv and set(lv) <= set(range(1, 16)), f"grey levels seen {lv}")
    check([times[k] for k in lv] == sorted(times[k] for k in lv) and len(set(times.values())) == len(lv),
          f"on-times not increasing with the level: {times}")
    check(n["stock"] == 1, "stock refresh ran while the app owns the screen")
    check(n["idle"] == 5 * 300 and seen, f"app on: idle {n['idle']}, dots lit {len(seen)}")
    # accelerometer for the app: 50 Hz timer while on, latest sample kept, stock 500 ms back after
    del sim["timer_start"][:]
    e.site(B.H_ACC_TICK, label="acc tick (app on)")
    check(sim["timer_start"] and sim["timer_start"][-1][1] == 655, f"app on: accel timer {sim['timer_start']}")
    for _ in range(3):
        e.site(B.H_LOOP, label="main loop (app on, accel fast)")
    check(sim["timer_start"][-1][1] == 655, f"app on: the main loop put the 500 ms accel timer back {sim['timer_start']}")
    n0 = e.u8(B.APP_ADDR + 110)
    for k, (x, y, z) in enumerate(((100, -200, 16000), (-5, 7, -9))):
        e.wr(S_COLS, struct.pack("<hh", 1, x)), e.wr(S_COLS + 64, struct.pack("<hh", 2, y))
        e.wr(S_COLS + 128, struct.pack("<hh", 3, z)), e.wr(ACC_CTX + 2, b"\x02")
        e.site(B.H_ACC_TAP, regs={UC_ARM_REG_R5: S_COLS, UC_ARM_REG_R6: S_COLS + 64, UC_ARM_REG_R4: S_COLS + 128},
               label="acc tap (app on)")
        got = struct.unpack("<hhh", e.rd(B.APP_ADDR + 104, 6))
        check(got == (x, y, z) and e.u8(B.APP_ADDR + 110) == (n0 + k + 1) & 0xFF,
              f"app accel sample {got} != {(x, y, z)}")
    # long press: the stock UI gets the screen back at once (no blank phase)
    e.mu.mem_write(FLAG, b"\x01")
    sim["btn"] = 1
    for i in range(5 * 45):
        e.site(B.H_DISPLAY, allowed=[(IDLE, IDLE + 2)], label="display (long press)")
    sim["btn"] = 0
    check(n["stock"] > 1, "long press did not give the screen back")
    k = n["stock"]
    e.site(B.H_DISPLAY, allowed=[], label="display (after long press)")
    check(n["stock"] == k + 1, "app came back after the long press")
    # short presses do not
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x01\x00")
    k = n["stock"]
    for i in range(5 * 60):
        sim["btn"] = 1 if (i // 5) % 30 < 20 else 0       # 20 frames held, 10 released
        e.site(B.H_DISPLAY, allowed=[(IDLE, IDLE + 2)], label="display (short presses)")
    sim["btn"] = 0
    check(n["stock"] == k, "short presses gave the screen back")

    # power: ~30 s without touch or tilt = pause (blank, stock timeout, accel slow); the next
    # screen-on resumes the app (not the stock UI), ignoring the waking press until it is released
    A = B.APP_ADDR
    u8 = lambda off: e.u8(A + off)
    idle_of = lambda: struct.unpack("<H", e.rd(A + 254, 2))[0]
    def frames(nf: int, label: str, allowed=((IDLE, IDLE + 2),)) -> None:
        for _ in range(5 * nf):
            e.site(B.H_DISPLAY, allowed=list(allowed), label=label)
    e.wr(A + 104, struct.pack("<hhhB", 100, 200, 8000, 1))
    frames(2, "display (idle start)")
    e.wr(A + 254, struct.pack("<H", 800))
    e.wr(A + 104, struct.pack("<hhhB", 100, 200 + 2000, 8000, 2))      # a tilt: activity
    frames(1, "display (tilt)")
    check(idle_of() < 3 and u8(10) == 0, f"tilt did not reset the idle count ({idle_of()})")
    e.wr(A + 254, struct.pack("<H", 805))
    k = n["stock"]
    frames(8, "display (pausing)")
    check(u8(10) == 2 and struct.unpack("<H", e.rd(IDLE, 2))[0] == 0x7000 and n["stock"] == k,
          f"no pause after ~30 s idle: closing {u8(10)} idle count {struct.unpack('<H', e.rd(IDLE, 2))[0]:#x}")
    del sim["timer_start"][:]
    e.site(B.H_ACC_TICK, label="acc tick (paused)")
    check(sim["timer_start"] and sim["timer_start"][-1][1] == 16384, f"paused: accel not slow {sim['timer_start']}")
    del ops[:]
    frames(2, "display (paused, blank)", allowed=())
    check(not ops and n["stock"] == k, "paused: not blank")
    e.mu.mem_write(IDLE, struct.pack("<H", 0))       # long press woke the screen
    sim["btn"] = 1
    frames(60, "display (resumed, press held)")
    check(n["stock"] == k and u8(10) == 0 and e.rd(A, 4) == struct.pack("<I", 0x41505031),
          f"no resume after the screen-on (stock calls {n['stock'] - k}, closing {u8(10)})")
    check(u8(12) == 255, f"resumed: the waking press was counted ({u8(12)})")
    sim["btn"] = 0
    frames(2, "display (released)")
    check(u8(12) == 0, "press not re-armed after the release")
    # app off (stock UI): a press that began on the time page (page 1) and is held ~1.5 s turns the
    # app on; a ~10 s hold reboots (sys_reset); the long press that exits can't restart the app
    PAGE = 0x200021E3
    e.mu.mem_write(PAGE, b"\x01")
    sim["btn"] = 1
    frames(45, "display (long press out)")
    frames(30, "display (still held after the exit)")
    sim["btn"] = 0
    is_on = lambda: e.rd(A, 4) == struct.pack("<I", 0x41505031)
    check(not is_on(), "the exiting long press turned the app on again")
    resets: list[int] = []
    def find_reset() -> int:                            # sys_reset: dsb, then the AIRCR value nearby
        for k in range(B.PATCH_OFF, len(img) - 4, 2):
            if img[k:k + 4] == b"\xbf\xf3\x4f\x8f" and struct.pack("<I", 0x05FA0004) in img[k:k + 40]:
                return BASE + k
        raise AssertionError("sys_reset not found")
    rst = find_reset()
    e.stubs[rst] = lambda _e: resets.append(1)
    SECS = 0x20002448
    clock = [1000]
    def hold(calls: int, label: str, page: int = 1, page_later: int | None = None, rate: int = 133) -> None:
        """Press for `calls` display calls at `rate` calls/s (the stock seconds counter advances)."""
        e.mu.mem_write(PAGE, bytes([page]))
        sim["btn"] = 0
        e.site(B.H_DISPLAY, allowed=[(IDLE, IDLE + 2)], label=label)
        sim["btn"] = 1
        for k in range(calls):
            if page_later is not None and k == 20:
                e.mu.mem_write(PAGE, bytes([page_later]))
            if k % rate == rate // 2:
                clock[0] += 1
                e.mu.mem_write(SECS, struct.pack("<I", clock[0]))
            e.site(B.H_DISPLAY, allowed=[(IDLE, IDLE + 2)], label=label)
        sim["btn"] = 0
        e.site(B.H_DISPLAY, allowed=[(IDLE, IDLE + 2)], label=label)
    e.mu.mem_write(SECS, struct.pack("<I", clock[0]))
    hold(190, "display (hold 1.4 s, time page)")
    check(not is_on(), "a 1.4 s hold turned the app on")
    hold(400, "display (hold 3 s, other page)", page=0x1B)
    check(not is_on(), "a hold on another page turned the app on")
    hold(201, "display (hold, page changes)", page=1, page_later=0x1B)
    check(is_on() and e.u8(A + 12) == 255, f"a hold begun on the time page: app on {is_on()}, press {e.u8(A + 12)}")
    hold(600, "display (the starting hold goes on, then a release)")
    check(is_on(), "the hold that started the app also exited it")
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x00\x00")
    e.mu.mem_write(IDLE, struct.pack("<H", 0))
    frames(2, "display (stock)")
    hold(40, "display (slow display: 20 calls/s, 2 s)", rate=20)
    check(is_on(), "a 2 s hold at 20 calls/s did not turn the app on")
    check(not resets, "reset during short holds")
    hold(1500, "display (exit, then held ~11 s)")
    check(not resets and not is_on(), f"display hook rebooted / app still on: {len(resets)}")
    # ~10 s hold = reboot, from the main loop (runs with the screen off too): stock seconds counter
    def main_hold(secs: int, steps_per_s: int = 2) -> None:
        sim["btn"] = 1
        for k in range(secs * steps_per_s):
            if k % steps_per_s == 0:
                clock[0] += 1
                e.mu.mem_write(SECS, struct.pack("<I", clock[0]))
            main_step(e, 1)
        sim["btn"] = 0
        main_step(e, 1)
    main_hold(9)
    check(not resets, "main loop: reboot after a 9 s hold")
    main_hold(11)
    check(len(resets) == 1, f"main loop: {len(resets)} reboots after an 11 s hold")
    del resets[:]
    clock[0] = 0x7F - 4                                  # the 7-bit seconds wrap during the hold
    main_hold(12)
    check(len(resets) == 1, f"main loop: {len(resets)} reboots across the seconds wrap")
    del resets[:]
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x01\x00")       # app on: the reboot hold works too
    main_hold(11)
    check(len(resets) == 1, f"main loop, app on: {len(resets)} reboots after an 11 s hold")
    del resets[:]
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x01\x00")
    frames(2, "display (app on after taps)")
    del sim["timer_start"][:]
    e.site(B.H_ACC_TICK, label="acc tick (app on after a hold)")
    check(sim["timer_start"] and sim["timer_start"][-1][1] == 655, f"app on after a hold: accel not fast {sim['timer_start']}")

    # app off (A2 00 or disconnect) = screen off the stock way: blank, idle count far past the
    # timeout; the next screen-on (count reset to 0) gives the stock UI back
    def off_cycle(how: str) -> None:
        k = n["stock"]
        ev_write(e, 0x686A, ctrl_h, b"\xa2\x00\x00")
        idle = struct.unpack("<H", e.rd(IDLE, 2))[0]
        check(idle == 0x7000, f"{how}: idle count {idle:#x} after app off")
        for _ in range(7):
            del ops[:]
            e.site(B.H_DISPLAY, allowed=[], label=f"display (closing, {how})")
            check(not ops and n["stock"] == k, f"{how}: not blank while closing")
        e.mu.mem_write(IDLE, struct.pack("<H", 5))       # stock timeout: screen off sets the count
        e.mu.mem_write(IDLE, struct.pack("<H", 0))       # next screen-on resets it
        e.site(B.H_DISPLAY, allowed=[], label=f"display (screen on again, {how})")
        check(n["stock"] == k + 1, f"{how}: stock UI not back after the next screen-on")
        e.site(B.H_DISPLAY, allowed=[], label=f"display (stock, {how})")
        check(n["stock"] == k + 2, f"{how}: app came back")
    off_cycle("a2")
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x01\x00")
    e.site(B.H_DISPLAY, allowed=[(IDLE, IDLE + 2)], label="display (app on again)")
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x00\x00")
    del sim["timer_start"][:]
    e.site(B.H_ACC_TICK, label="acc tick (app off)")
    check(sim["timer_start"] and sim["timer_start"][-1][1] == 16384, f"app off: accel timer {sim['timer_start']}")
    e.mu.mem_write(IDLE, struct.pack("<H", 0))
    e.site(B.H_DISPLAY, allowed=[], label="display (stock again)")
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x01\x00")
    e.site(B.H_DISPLAY, allowed=[(IDLE, IDLE + 2)], label="display (app on again)")
    k = n["stock"]
    e.site(B.H_DISC, label="disconnect")
    for _ in range(5):
        e.site(B.H_DISPLAY, allowed=[(IDLE, IDLE + 2)], label="display (after disconnect)")
    check(n["stock"] == k, "app stopped at the disconnect (it must keep running)")
    ev_write(e, 0x686A, ctrl_h, b"\xa2\x01\x00")
    e.site(B.H_BOOT, label="boot")
    k = n["stock"]
    e.site(B.H_DISPLAY, allowed=[], label="display (after boot)")
    check(n["stock"] == k + 1, "app resumed after a reset")
    return {"dots_lit": len(seen), "frames": 300, "ontime": [times[k] for k in lv]}


emu.GATES += [("display", lambda s, i, y: gate_display(i)), ("button", lambda s, i, y: gate_button(i))]
verify = emu.verify

if __name__ == "__main__":
    emu.cli()
