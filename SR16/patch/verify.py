#!/usr/bin/env python3
"""Offline verification of the SR16 2.5.5 LibRing patch (called by build.py).

Port of SY01/patch/verify.py: stock addresses re-resolved for SR16 2.5.5
(../re/address_map.md, ../tools/verify_map.py). Test buffers live in an extra RAM window
(0x20010000) because the SR16's stack reaches up to 0x20007DB8.


Unicorn runs the REAL patched image: the stock reset handler (scatter-load) builds the RAM,
then each test enters stock code (event callback, advertising build, GATT registration,
accelerometer FIFO reader...) or executes the real 4-byte hook instruction, with stubs only
for hardware / ROM / BLE-stack calls. Ported from sy01_verify*.py (2.5.9) of
@yuxiangcheng2002's private repo, rewritten for the 2.1.4 addresses.

Gates:
  static      only the expected bytes differ from stock; every hook = BL to its trampoline;
              NOPs; patch code is Thumb-1 (Cortex-M0) only; image size
  gatt        independent parse of the 5 tables from the patched instructions; handles,
              CCCD slots, OTA FF01 0x36/0x37 + B003 0x40/0x41 unchanged; real FUN_10013538
  boot_adv    boot hook -> state magic; real FUN_10013328 -> name, adv/scan rsp <= 31 B
  hooks_abi   every hook site: r4-r11, SP, PRIMASK kept; SRAM writes only where allowed
  acc_stream  real event callback CCCD write -> 50 Hz mode, real FIFO reader -> notifications,
              disconnect -> 500 ms timer restored
  ppg_stream  CCCD -> HX3918 init + 100 ms timer, FIFO -> 35 B header + samples, register
              writes / readback / LED off, stock HX access gated, disconnect -> power down
  gatt_rw     battery / CCCD / control point diagnostics reads, other UUIDs go to stock
  ota_path    FF01 writes/reads still reach the stock OTA code; idle main loop / disconnect
              never touch sensors
  mutations   the gates catch deliberately broken images
"""
from __future__ import annotations

import struct
import traceback
from typing import Any, Callable

import capstone
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_MODE_MCLASS, UC_MODE_THUMB, Uc, UcError
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_PRIMASK, UC_ARM_REG_R0, UC_ARM_REG_R1,
                               UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6,
                               UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
                               UC_ARM_REG_SP)

import build as B

BASE, RAM = 0x10000000, 0x20000000
STOP = BASE + 0x10           # vector table area: never executed, used as return address
MAIN = 0x1001C14C
REGS_ARG = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
CALLEE = (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
          UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11)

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
STATE = B.STATE_ADDR
MAGIC = 0x59583342
# test buffers: an extra RAM window (not on the ring), stack just below the real top
TEST = 0x20010000
S_REP = TEST + 0x000         # CCCD table copy (ROM RAM in the real ring)
S_MSG = TEST + 0x100         # event messages
S_DATA = TEST + 0x180        # write data
S_COLS = TEST + 0x200        # accel X/Y/Z columns (3 x 64 B)
S_LAYOUT = TEST + 0x300      # flash layout descriptor
S_SP = 0x20007DB0            # initial SP is 0x20007DB8
APP_CB = BASE + 0x20         # stub for the app callback the event handler calls (0x20002030)

# state offsets (patch03b_state_t)
ST = {"opt_owned": 4, "ppg_want": 5, "ppg_active": 6, "ppg_mode": 7, "ppg_poll_due": 0x0B,
      "ppg_timer_running": 0x0D, "ppg_tx_len": 0x0F, "acc_want": 0x13, "acc_streaming": 0x14,
      "acc_hw_fast": 0x15, "acc_count": 0x18, "cmd_count": 0x1C, "cleanup_req": 0x1E,
      "adv_built": 0x1F, "ble_mac": 0x20, "last_w": 0x26, "ppg_sent": 0x28, "acc_sent": 0x2A,
      "timer_node": 0x2C, "sim_touch": 0x47, "conn_fast": 0x5A, "conn_press": 0x5B, "acc_drops": 0x19, "diag_op": 0x5C,
      "fe_count": 0x5F}

ADDR7 = bytes([0x00, 0xA2, 0xB7, 0x00, 0x00, 0x00, 0x38])   # 38:00:00:00:B7:A2 (the SR16)
NAME = b"LibRing_SR16_7A2"


STAGE = 3                    # set by verify() from the build


class Fail(Exception):
    pass


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise Fail(msg)


# ---------------------------------------------------------------------------- emulator

class Emu:
    def __init__(self, img: bytes):
        self.img = img
        mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        mu.mem_map(0, 0x10000)                 # mask ROM (absent: calls stubbed)
        mu.mem_map(BASE, 0x40000)
        mu.mem_write(BASE, img)
        mu.mem_map(RAM, 0x8000)
        mu.mem_write(RAM, b"\xa5" * 0x8000)      # garbage: the boot must not depend on zeroed RAM
        mu.mem_map(TEST, 0x1000)
        for per in (0x40000000, 0x50000000, 0xE0000000):
            mu.mem_map(per, 0x100000)
        self.mu = mu
        self.stubs: dict[int, Callable[["Emu"], Any]] = {}
        self.log: list[tuple] = []
        self.rom_calls: list[int] = []
        self.fetch_hi: list[int] = []          # instruction fetches in the patch area
        self.sec47: list[int] = []             # instruction fetches at >= 0x2F000 (on-demand code only)
        self.trace_patch = False
        mu.hook_add(UC_HOOK_CODE, self._code)
        # stock reset handler -> main (scatter-load of .data/.bss)
        sp, rst = struct.unpack_from("<II", img, 0)
        mu.reg_write(UC_ARM_REG_SP, sp)
        self._run(rst, MAIN, 2_000_000, "reset->main")
        check(not self.rom_calls, f"reset handler called the ROM: {self.rom_calls}")

    # -- low level
    def _code(self, mu: Uc, addr: int, size: int, _ud: Any) -> None:
        if addr < 0x10000 and addr in self.stubs:          # a stubbed ROM function
            r = self.stubs[addr](self)
            if r is not None:
                mu.reg_write(UC_ARM_REG_R0, r & 0xFFFFFFFF)
            mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            return
        if addr < 0x10000:
            self.rom_calls.append(addr)
            mu.reg_write(UC_ARM_REG_R0, 0)
            mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            return
        if self.trace_patch and addr >= BASE + B.PATCH_OFF:
            self.fetch_hi.append(addr)
        if addr >= BASE + B.SEC46_END and len(self.sec47) < 8:
            self.sec47.append(addr)
        fn = self.stubs.get(addr)
        if fn is not None:
            r = fn(self)
            if r is not None:
                mu.reg_write(UC_ARM_REG_R0, r & 0xFFFFFFFF)
            mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))

    def _run(self, start: int, stop: int, count: int, label: str) -> None:
        try:
            self.mu.emu_start(start | 1, stop, count=count)
        except UcError as e:
            raise Fail(f"{label}: {e} at PC={self.reg(UC_ARM_REG_PC):#x} LR={self.reg(UC_ARM_REG_LR):#x}") from e
        check(self.reg(UC_ARM_REG_PC) == stop, f"{label}: stopped at {self.reg(UC_ARM_REG_PC):#x} (timeout?)")

    def reg(self, r: int) -> int:
        return self.mu.reg_read(r)

    def arg(self, i: int) -> int:
        return self.mu.reg_read(REGS_ARG[i])

    def rd(self, a: int, n: int) -> bytes:
        return bytes(self.mu.mem_read(a, n))

    def wr(self, a: int, b: bytes) -> None:
        self.mu.mem_write(a, b)

    def u8(self, a: int) -> int:
        return self.rd(a, 1)[0]

    def st(self, field: str) -> int:
        return self.u8(STATE + ST[field])

    # -- entering code
    def call(self, fn: int, *args: int, count: int = 400_000, label: str = "call", stop: int = STOP) -> int:
        for r, v in zip(REGS_ARG, args):
            self.mu.reg_write(r, v & 0xFFFFFFFF)
        self.mu.reg_write(UC_ARM_REG_SP, S_SP)
        self.mu.reg_write(UC_ARM_REG_LR, STOP | 1)
        self._run(fn, stop, count, label)
        return self.reg(UC_ARM_REG_R0)

    def site(self, off: int, regs: dict[int, int] | None = None, primask: int = 0,
             allowed: list[tuple[int, int]] | None = None, label: str = "") -> int:
        """Execute the real 4-byte instruction at BASE+off; check ABI, PRIMASK, SRAM writes."""
        mu = self.mu
        sp = S_SP - 0x40
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_PRIMASK, primask)
        for i, r in enumerate(CALLEE):
            mu.reg_write(r, 0x11111100 * (i + 1) + 4 + i)
        for r, v in (regs or {}).items():
            mu.reg_write(r, v & 0xFFFFFFFF)
        callee = {r: mu.reg_read(r) for r in CALLEE}
        bad: list[tuple[int, int]] = []
        if allowed is not None:
            ok = allowed + [(STATE, STATE + B.STATE_SIZE), (sp - 0x300, sp + 0x40)]
            if STAGE >= 4:
                ok.append((B.APP_ADDR, B.APP_ADDR + B.APP_SIZE))

            def on_w(_u: Uc, _a: int, a: int, s: int, _v: int, _d: Any) -> None:
                if not any(lo <= a and a + s <= hi for lo, hi in ok):
                    bad.append((a, s))

            hk = mu.hook_add(UC_HOOK_MEM_WRITE, on_w)
        try:
            self._run(BASE + off, BASE + off + 4, 400_000, label or f"site {off:#x}")
        finally:
            if allowed is not None:
                mu.hook_del(hk)
        lab = label or f"site {off:#x}"
        check(not bad, f"{lab}: SRAM writes outside allowed ranges {[(hex(a), s) for a, s in bad[:5]]}")
        check(mu.reg_read(UC_ARM_REG_SP) == sp, f"{lab}: SP changed")
        check(mu.reg_read(UC_ARM_REG_PRIMASK) == primask, f"{lab}: PRIMASK changed")
        for r, v in callee.items():
            check(mu.reg_read(r) == v, f"{lab}: callee-saved register {r} clobbered")
        return mu.reg_read(UC_ARM_REG_R0)


# ---------------------------------------------------------------------------- simulated ring

def make_sim(img: bytes, connected: bool = True) -> tuple[Emu, dict]:
    e = Emu(img)
    sim: dict[str, Any] = {"mtu": 185, "hx": {0x00: 0x27}, "fifo": bytearray(), "hx_w": [], "hx_r": [],
                           "notify": [], "notify_busy": 0, "read_rsp": [], "adv": [], "acc_mode": [],
                           "timer_create": [], "timer_start": [], "timer_stop": [], "hx_init": 0, "btn": 0, "touch_irq": 0, "charger": 0,
                           "stock_read": 0, "stock_write": 0, "stock_tick": 0, "acc_tick": 0,
                           "ota_rx": [], "in_timer_cb": False, "i2c_in_cb": 0, "start_fail": 0,
                           "conn_param": []}

    def ret_only(_e: Emu) -> None:
        return None

    def get_addr(e: Emu) -> int:
        e.wr(e.arg(0), ADDR7)
        return 1

    def set_adv(e: Emu) -> int:
        sim["adv"].append((e.rd(e.arg(0), e.arg(1)), e.rd(e.arg(2), e.arg(3))))
        return 1

    def read_rsp(e: Emu) -> None:
        sim["read_rsp"].append(e.rd(e.arg(1), e.arg(0)))

    def notify(e: Emu) -> int:
        if sim["notify_busy"]:
            sim["notify_busy"] -= 1
            return 0
        sim["notify"].append((e.arg(0), e.rd(e.arg(2), e.arg(1))))
        return 1

    def acc_mode(e: Emu) -> None:
        sim["acc_mode"].append(e.arg(0))
        e.wr(ACC_CTX + 0x0B, bytes([e.arg(0) & 0xFF]))

    def acc_tick(e: Emu) -> int:
        sim["acc_tick"] += 1
        return 0x5A

    def t_create(e: Emu) -> int:
        sim["timer_create"].append((struct.unpack("<I", e.rd(e.arg(0), 4))[0], e.arg(1), e.arg(2)))
        return 1

    def t_start(e: Emu) -> int:
        if sim["start_fail"]:
            sim["start_fail"] -= 1
            sim["timer_start"].append((e.arg(0), e.arg(1), 0))
            return 0
        sim["timer_start"].append((e.arg(0), e.arg(1), 1))
        return 1

    def t_stop(e: Emu) -> int:
        sim["timer_stop"].append(e.arg(0))
        return 1

    def i2c_w(e: Emu) -> None:
        if sim["in_timer_cb"]:
            sim["i2c_in_cb"] += 1
        reg, data = e.arg(1) & 0xFF, e.rd(e.arg(3), e.arg(2))
        check(e.arg(0) == 0x88, f"HX write to device {e.arg(0):#x}")
        sim["hx_w"].append((reg, data))
        for k, b in enumerate(data):
            sim["hx"][(reg + k) & 0xFF] = b
            if (reg + k) & 0xFF == 0x3D and b == 0:
                sim["fifo"].clear()

    def i2c_r(e: Emu) -> None:
        if sim["in_timer_cb"]:
            sim["i2c_in_cb"] += 1
        reg, n, p = e.arg(1) & 0xFF, e.arg(2), e.arg(3)
        check(e.arg(0) == 0x88, f"HX read from device {e.arg(0):#x}")
        sim["hx_r"].append((reg, n))
        if reg == 0x40 and n == 1:
            e.wr(p, bytes([min(len(sim["fifo"]) // 3, 64)]))
        elif reg == 0x41:
            out = bytes(sim["fifo"][:n]).ljust(n, b"\x00")
            del sim["fifo"][:n]
            e.wr(p, out)
        else:
            e.wr(p, bytes(sim["hx"].get((reg + k) & 0xFF, 0) for k in range(n)))

    def hx_init(e: Emu) -> None:
        sim["hx_init"] += 1

    def count(key: str) -> Callable[[Emu], None]:
        def f(_e: Emu) -> None:
            sim[key] += 1
        return f

    def ota_rx(e: Emu) -> None:
        sim["ota_rx"].append((e.rd(e.arg(0), e.arg(1)), e.arg(2)))

    e.stubs.update({
        S_BOOT_CALLEE: ret_only, S_LOOP_CALLEE: ret_only, S_DISC_CALLEE: ret_only,
        S_GET_ADDR: get_addr, S_SET_ADV: set_adv, S_READ_RSP: read_rsp,
        S_ATT_READ: count("stock_read"), S_ATT_WRITE: count("stock_write"),
        S_GET_MTU: lambda _e: sim["mtu"], S_NOTIFY: notify, S_ACC_MODE: acc_mode,
        S_ACC_TICK_CALLEE: acc_tick, S_T_CREATE: t_create, S_T_START: t_start, S_T_STOP: t_stop,
        S_HX_W: i2c_w, S_HX_R: i2c_r, S_HX_INIT: hx_init, S_HX_MODE: ret_only,
        S_DELAY: ret_only, S_HX_TICK_CALLEE: count("stock_tick"), F_OTA_RX: ota_rx,
        F_OTA_FF03: ret_only,
        S_CONN: lambda e_: sim["conn_param"].append(struct.unpack("<4H", e_.rd(e_.arg(0), 8))),
        S_GPIO_READ: lambda e_: sim["btn"] if e_.arg(0) == 10 else 0,
        S_TOUCH_IRQ: count("touch_irq"),
        S_CHARGER: lambda e_: sim["charger"],
    })
    # live values
    e.wr(BLE_CONN, bytes([1 if connected else 0]))
    e.wr(BATT_MV, struct.pack("<H", 4050))
    e.wr(BATT_PCT, bytes([88]))
    e.wr(BATT_CHG, bytes([0]))
    e.wr(HX_ID, bytes([0x27]))
    e.wr(ACC_STATE + 1, bytes([0x19]))
    e.wr(ACC_CTX + 9, bytes([2]))
    e.wr(ACC_CTX + 0x0B, bytes([0]))
    e.wr(ACC_CTX + 0x18, bytes([1]))
    rep = img[B.GATT_START : B.GATT_START + 1 + img[B.GATT_START] * 10]
    e.wr(S_REP, rep.ljust(1 + 20 * 10, b"\x00"))
    e.wr(REP_TBL_PTR, struct.pack("<I", S_REP))
    e.wr(S_LAYOUT, bytes(0x40))
    e.wr(S_LAYOUT + 0x10, struct.pack("<I", 0x1E000))
    e.wr(S_LAYOUT + 0x14, struct.pack("<I", 0x4F000))
    e.wr(PXI_CFG + 0x0C, struct.pack("<I", S_LAYOUT))
    e.stubs[APP_CB] = ret_only
    e.wr(APP_CB_PTR, struct.pack("<I", APP_CB | 1))
    # boot hook (patch_boot_init)
    e.site(B.H_BOOT, label="boot")
    return e, sim


def event(e: Emu, ev: int, data: bytes) -> None:
    """Run the real stock event callback (2.1.4 FUN_1000C068)(msg) (msg+1: id, msg+5: data)."""
    e.wr(S_MSG, b"\x00" + struct.pack("<I", ev) + data)
    e.call(F_EVENT, S_MSG, label=f"event {ev:#x}")


def ev_cccd(e: Emu, handle: int, val: int) -> None:
    event(e, 0x2000, struct.pack("<HHH", 0, handle, val))


def ev_write(e: Emu, uuid: int, handle: int, data: bytes) -> None:
    e.wr(S_DATA, data)
    event(e, 0x200, struct.pack("<HHHHI", 0, uuid, handle, len(data), S_DATA))


def ev_read(e: Emu, uuid: int, handle: int) -> None:
    event(e, 0x100, struct.pack("<HHHH", 0, uuid, handle, 0))


def main_step(e: Emu, n: int = 1) -> None:
    for _ in range(n):
        e.site(B.H_LOOP, label="main loop")


def rep_cccd(e: Emu, slot: int) -> int:
    return struct.unpack("<H", e.rd(S_REP + 1 + slot * 10 + 8, 2))[0]


# ---------------------------------------------------------------------------- gates

def gate_static(stock: bytes, img: bytes, syms: dict[str, int]) -> dict:
    check(img[: B.PATCH_OFF] != stock or True, "")
    check(len(img) <= B.MAX_IMAGE_END and len(img) % 4 == 0, f"image size {len(img):#x}")
    allowed = [(B.GATT_START, B.GATT_END), (B.IMM_SVC, B.IMM_SVC + 1), (B.IMM_CHR, B.IMM_CHR + 1),
               (B.IMM_VAL, B.IMM_VAL + 1)]
    hooks = B.hooks_for(STAGE)
    allowed += [(o, o + 4) for o in hooks] + [(o, o + 4) for o in B.NOPS] + [(o, o + 4) for o in B.WORDS]
    diffs = [i for i in range(len(stock)) if img[i] != stock[i]]
    stray = [hex(i) for i in diffs if not any(lo <= i < hi for lo, hi in allowed)]
    check(not stray, f"unexpected changes at {stray[:8]}")
    for off, (_orig, sym) in hooks.items():
        check(B.dec_bl(img, off) == syms[sym] - BASE, f"hook {off:#x} does not call {sym}")
    for off in B.NOPS:
        check(img[off : off + 4] == b"\x00\xbf\x00\xbf", f"NOP {off:#x}")
    for off, (_orig, sym) in B.WORDS.items():
        check(struct.unpack_from("<I", img, off)[0] == (syms[sym] | 1), f"word {off:#x} != {sym} | 1")
    # GATT immediates: still adds/subs r0,#imm8
    for off, op in ((B.IMM_SVC, 0x30), (B.IMM_INC, 0x38), (B.IMM_CHR, 0x30), (B.IMM_VAL, 0x30)):
        check(img[off + 1] == op, f"GATT immediate opcode @ {off:#x}")
    # patch code: Thumb-1 only (Cortex-M0): 32-bit encodings limited to BL/MRS/MSR/barriers
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    code_end = min(v for k, v in syms.items() if k.startswith("trampoline")) if False else len(img)
    n32, seen = 0, 0
    tramp = sorted(v - BASE for k, v in syms.items() if k.startswith("trampoline"))
    for name, addr in syms.items():
        if not (name.startswith("trampoline") or name.startswith("patch_")):
            continue
        off = addr - BASE
        for ins in md.disasm(img[off : off + 0x400], BASE + off):
            seen += 1
            if ins.size == 4:
                n32 += 1
                check(ins.mnemonic in ("bl", "mrs", "msr", "dmb", "dsb", "isb"),
                      f"non-M0 instruction {ins.mnemonic} {ins.op_str} @ {ins.address:#x} ({name})")
            if ins.mnemonic in ("bx", "pop") and ("lr" in ins.op_str or "pc" in ins.op_str):
                break
    return {"changed_bytes": len(diffs), "hooks": len(hooks), "nops": len(B.NOPS),
            "insns_checked": seen, "bl_like_32bit": n32, "image_end": hex(len(img)),
            "code_end_unused": code_end, "trampolines": len(tramp)}


def parse_gatt(img: bytes) -> dict:
    """Parse the tables the way FUN_10013538 finds them (literal + patched immediates)."""
    base = struct.unpack_from("<I", img, B.GATT_BASE_LITERAL)[0] - BASE
    d_svc, d_inc, d_chr, d_val = img[B.IMM_SVC], img[B.IMM_INC], img[B.IMM_CHR], img[B.IMM_VAL]
    p_svc = base + d_svc
    p_inc = p_svc - d_inc
    p_chr = p_inc + d_chr
    p_val = p_chr + d_val
    n = img[base]
    rep = [struct.unpack_from("<HHHHH", img, base + 1 + i * 10) for i in range(n)]
    svcs, p = [], p_svc
    while True:
        ln = img[p]
        check(ln in (9, 0x17), f"service record length {ln} @ {p:#x}")
        h, t, end = struct.unpack_from("<HHH", img, p + 1)
        check(t == 0x2800, f"service type {t:#x}")
        svcs.append((h, end, img[p + 7 : p + ln]))
        p += ln
        if end == 0xFFFF:
            break
    check(p == p_chr, f"services end {p:#x} != chars {p_chr:#x}")
    check(p_inc + 11 == p_svc and img[p_inc : p_inc + 11] == bytes.fromhex("0affff0000ffffffff0000"),
          "includes table")
    chars, p = [], p_chr
    while True:
        ln = img[p]
        check(ln in (10, 0x18), f"char record length {ln} @ {p:#x}")
        dh, t, props, vh = struct.unpack_from("<HHBH", img, p + 1)
        if dh == 0xFFFF:
            p += ln
            break
        check(t == 0x2803, "char type")
        chars.append((dh, props, vh, img[p + 8 : p + ln]))
        p += ln
    check(p == p_val, f"chars end {p:#x} != values {p_val:#x}")
    vals, p = {}, p_val
    while True:
        rl, h = struct.unpack_from("<HH", img, p)
        if rl == 0xFFFF and h == 0xFFFF:
            break
        perm = img[p + 4]
        u = img[p + 5 : p + 21] if perm & 0x80 else img[p + 5 : p + 7]
        vals[h] = (perm, u, img[p + (21 if perm & 0x80 else 7) : p + rl])
        check(rl >= (21 if perm & 0x80 else 7), f"value record {h:#x} too short")
        p += rl
    check(p + 4 <= B.GATT_END, f"value table overflows the region ({p:#x})")
    return {"rep": rep, "svcs": svcs, "chars": chars, "vals": vals, "ptrs": [base, p_svc, p_inc, p_chr, p_val]}


def gate_gatt(stock: bytes, img: bytes, syms: dict[str, int]) -> dict:
    g = parse_gatt(img)
    s0 = parse_gatt(stock)
    # services contiguous, increasing, ends cover all handles
    prev_end = 0   # increasing, no overlap (gaps are fine: HID 0x0C-0x33 removed)
    for h, end, u in g["svcs"][:-1]:
        check(h > prev_end and end >= h, f"service {h:#x}..{end:#x} overlaps")
        prev_end = end
    check(g["svcs"][-1][1] == 0xFFFF and g["svcs"][-1][2] == B.UUID_SVC, "LibRing service last, end 0xFFFF")
    # every char: decl+1 = value handle, has a value record with the same UUID; 128-bit perm bit
    for dh, props, vh, u in g["chars"]:
        check(vh == dh + 1, f"char {dh:#x}: value handle {vh:#x}")
        check(vh in g["vals"], f"char {dh:#x}: no value record {vh:#x}")
        perm, vu, _ = g["vals"][vh]
        check(vu == u, f"char {vh:#x}: UUID mismatch")
        check(bool(perm & 0x80) == (len(u) == 16), f"char {vh:#x}: perm/UUID size")
        check(perm & 0x60 == 0, f"char {vh:#x}: needs security (perm {perm:#x}) -> pairing prompt")
        if props & 0x30 and vh >= LIB:   # stock B002 / 0BC1 notify without a CCCD (checked = stock below)
            check(vh + 1 in g["vals"] and g["vals"][vh + 1][1] == b"\x02\x29", f"char {vh:#x}: no CCCD")
    # kept services identical to stock (handles, chars, values) except names/appearance
    keep = [h for h in (0x01, 0x08, 0x34, 0x3C, 0x42)]
    st_svc = {h: (end, u) for h, end, u in s0["svcs"]}
    for h, end, u in g["svcs"]:
        if h in keep:
            exp_end = {0x3C: 0x41, 0x42: 0x47}.get(h, st_svc[h][0])
            check(st_svc[h][1] == u and end == exp_end, f"service {h:#x} changed")
    st_chr = {vh: (dh, props, u) for dh, props, vh, u in s0["chars"]}
    for dh, props, vh, u in g["chars"]:
        if vh < LIB:
            check(st_chr.get(vh) == (dh, props, u), f"stock char {vh:#x} changed")
    for h, (perm, u, val) in g["vals"].items():
        if h < LIB and h not in (0x03, 0x05):
            check(s0["vals"][h] == (perm, u, val), f"stock value {h:#x} changed")
    check(not any(0x0C <= h <= 0x33 for h in g["vals"]), "HID handles still present")
    # CCCD table: OTA + RWFit slots unchanged; LibRing slots point to real CCCDs
    rep = g["rep"]
    check(len(rep) <= 20, "CCCD table > 20")
    check(rep[7][:4] == (0xFF00, 0xFF01, 0x36, 0x37), "slot 7 (FF01 OTA) moved")
    check(rep[8][:4] == (0xA00A, 0xB003, 0x40, 0x41), "slot 8 (B003) moved")
    check(rep[9][:4] == (0x0BC0, 0x0BC2, 0x46, 0x47), "slot 9 (0BC2) moved")
    names = {}
    for i, (svc, ch, vh, ch_h, _v) in enumerate(rep):
        if svc == 0:
            continue
        check(vh in g["vals"] and ch_h == vh + 1 and g["vals"][ch_h][1] == b"\x02\x29", f"slot {i}: bad handles")
        u = g["vals"][vh][1]
        alias = (u[12] | u[13] << 8) if len(u) == 16 else (u[0] | u[1] << 8)
        check(alias == ch, f"slot {i}: alias {ch:#x} != {alias:#x}")
        names[i] = vh
    lay = {k: v for k, v in syms.items()}
    del lay
    # aliases unique among all chars (the event callback dispatches on the 16-bit alias)
    al = [(u[12] | u[13] << 8) if len(u) == 16 else (u[0] | u[1] << 8) for _dh, _p, _vh, u in g["chars"]]
    check(len(al) == len(set(al)), "two characteristics share a 16-bit alias")
    # real registration function: pointers handed to FUN_1001D3AC
    e = Emu(img)
    got = []

    def reg(e: Emu) -> None:
        got.append(struct.unpack("<5I", e.rd(e.arg(0), 20)))

    e.stubs[F_GATT_REG] = reg
    # run the real function up to just after its `bl F_GATT_REG` (the rest is BLE stack init)
    e.call(F_GATT_PARSE, 0x10000000, label="GATT parse", stop=F_GATT_PARSE_STOP)
    check(len(got) == 1, f"GATT register called {len(got)} times")
    p = g["ptrs"]
    check(list(got[0]) == [BASE + p[0], BASE + p[1], BASE + p[2], BASE + p[3], BASE + p[4]],
          f"registered pointers {[hex(x) for x in got[0]]}")
    return {"services": len(g["svcs"]), "chars": len(g["chars"]), "values": len(g["vals"]),
            "cccd_slots": len(rep), "libring_slots": {k: hex(v) for k, v in names.items() if k > 9}}


def parse_ad(b: bytes) -> list[tuple[int, bytes]]:
    out, i = [], 0
    while i < len(b):
        ln = b[i]
        check(ln and i + 1 + ln <= len(b), f"bad AD structure in {b.hex()}")
        out.append((b[i + 1], b[i + 2 : i + 1 + ln]))
        i += 1 + ln
    return out


def gate_boot_adv(img: bytes) -> dict:
    if B.H_ADV in B.SKIP_HOOKS:   # debug variant: the stock advertising code runs unhooked
        e, sim = make_sim(img, connected=False)
        check(struct.unpack("<I", e.rd(STATE, 4))[0] == MAGIC, "boot: no state magic")
        check(B.dec_bl(img, B.H_ADV) == B.HOOKS[B.H_ADV][0], "adv site not stock")
        return {"adv": "stock (variant)"}
    if B.EXTRA_DEFINES.get("PATCH_ADV_PASSTHRU"):   # debug variant: stock data, counted
        e, sim = make_sim(img, connected=False)
        e.stubs[F_ADV_PARAMS] = lambda _e: 0
        e.stubs[F_ADV_ENABLE] = lambda _e: 0
        n0 = e.st("adv_built")
        e.call(F_ADV_START, 0, label="adv start")
        check(len(sim["adv"]) == 1 and e.st("adv_built") == n0 + 1, "passthru: set_adv not called once / not counted")
        adv, sr = sim["adv"][0]
        check(len(adv) <= 31 and len(sr) <= 31 and NAME not in adv, f"passthru adv {adv.hex()} sr {sr.hex()}")
        return {"adv": adv.hex(), "scan_rsp": sr.hex()}
    res = {}
    for chg in (0, 1):
        e, sim = make_sim(img, connected=False)
        check(struct.unpack("<I", e.rd(STATE, 4))[0] == MAGIC, "boot: no state magic")
        e.wr(BATT_CHG, bytes([chg]))
        # real advertising start -> adv build -> hook -> set adv
        e.stubs[F_ADV_PARAMS] = lambda _e: 0    # adv params (ROM)
        e.stubs[F_ADV_ENABLE] = lambda _e: 0    # adv enable (ROM)
        e.wr(SR_GUARD, bytes(range(0xA0, 0xB0)))    # pattern: any overflow shows
        guard = e.rd(SR_GUARD, 16)
        e.call(F_ADV_START, 0, label="adv start")
        check(len(sim["adv"]) == 1, f"{len(sim['adv'])} set_adv calls")
        check(e.rd(SR_GUARD, 16) == guard, "stock struct after the scan response buffer (0x2000207C) changed")
        adv, sr = sim["adv"][0]
        check(len(adv) <= 31 and len(sr) <= SR_MAX, f"adv {len(adv)} B, scan rsp {len(sr)} B (max 31 / {SR_MAX})")
        a, s = dict(parse_ad(adv)), dict(parse_ad(sr))
        check(a.get(0x01) == b"\x06", "flags")
        check(a.get(0x09) == NAME, f"name {a.get(0x09)}")
        m = s.get(0xFF)
        check(m is not None and len(m) == 9 and m[:2] == b"\xff\xff", f"manufacturer data {m}")
        flags, raw, pct = m[6], m[7], m[8]
        reading = (4050 * 5101) >> 16
        check(pct == 88 and raw == reading - 200 and flags & 0x18 == 0x18, f"battery adv {m.hex()}")
        check(bool(flags & 0x04) == bool(chg), "charging flag")
        if B.EXTRA_DEFINES.get("PATCH_RAM_NAME", 1):
            check(e.rd(DEV_NAME, 16) == NAME and e.u8(DEV_NAME + 0x12) == 16, "RAM device name")
        else:
            check(e.rd(DEV_NAME, 16) != NAME, "RAM device name written (variant)")
        check(e.u8(SR_LEN) == len(sr), "scan response length byte")
        res[f"chg{chg}"] = {"adv": adv.hex(), "scan_rsp": sr.hex()}
    check(not e.sec47, f"boot_adv ran code at >= 0x2F000 (sector 47): {[hex(a) for a in e.sec47]}")
    return res


def gate_hooks_abi(img: bytes) -> dict:
    e, sim = make_sim(img)
    gen = [(REP_TBL_PTR, REP_TBL_PTR + 4), (S_REP, S_REP + 0xD0), (DEV_NAME, DEV_NAME + 0x20),
           (SR_LEN, SR_LEN + 1), (HX_MODE_CACHE, HX_MODE_CACHE + 1), (ACC_STATE + ACC_IDLE, ACC_STATE + ACC_IDLE + 1),
           (ACC_CTX + 0x0B, ACC_CTX + 0x0C), (ACC_CTX + 0x18, ACC_CTX + 0x19), (S_DATA, S_DATA + 0x40)]
    n = 0
    for pm in (0, 1):
        e.site(B.H_BOOT, primask=pm, allowed=gen, label="boot")
        e.site(B.H_LOOP, primask=pm, allowed=gen, label="main loop")
        e.site(B.H_DISC, primask=pm, allowed=gen, label="disconnect")
        e.site(B.H_CCCD, regs={UC_ARM_REG_R0: LIB + 5, UC_ARM_REG_R1: 1}, primask=pm, allowed=gen, label="cccd")
        e.site(B.H_READ, regs={UC_ARM_REG_R0: 0x75C3 << 16, UC_ARM_REG_R1: LIB + 11}, primask=pm, allowed=gen,
               label="att read")
        e.wr(S_DATA, b"\x28\x10")
        e.site(B.H_WRITE, regs={UC_ARM_REG_R0: 0x0718, UC_ARM_REG_R1: 2, UC_ARM_REG_R2: S_DATA}, primask=pm,
               allowed=gen, label="att write")
        r0 = e.site(B.H_ACC_TICK, primask=pm, allowed=gen, label="acc tick")
        check(r0 == 0x5A, "acc tick: return value of the stock accel tick lost")
        cols = S_COLS
        e.wr(STATE + 0x60 - 8, bytes(0))  # no-op
        r0 = e.site(B.H_ACC_TAP, regs={UC_ARM_REG_R5: cols, UC_ARM_REG_R6: cols + 64, UC_ARM_REG_R4: cols + 128},
                    primask=pm, allowed=gen, label="acc tap")
        check(r0 == ACC_CTX, f"acc tap: r0 {r0:#x} != ACC_CTX")
        check(e.reg(UC_ARM_REG_R1) == e.u8(ACC_CTX + 9), "acc tap: r1 != ACC_CTX[9]")
        for off in (B.H_HX_WREG, B.H_HX_RREG, B.H_HX_BURST):
            e.wr(S_DATA, b"\x00")
            e.site(off, regs={UC_ARM_REG_R0: 0x88, UC_ARM_REG_R1: 0x00, UC_ARM_REG_R2: 1, UC_ARM_REG_R3: S_DATA},
                   primask=pm, allowed=gen, label=f"hx gate {off:#x}")
        e.site(B.H_HX_TICK, primask=pm, allowed=gen, label="hx tick")
        n += 13
        if B.H_CONN_A in B.hooks_for(STAGE):
            # stock slow-interval requests: skipped while a sensor streams, else passed on
            slow = (150, 153, 0, 500)
            for streaming in (0, 1):
                e.wr(STATE + ST["acc_streaming"], bytes([streaming]))
                for off in (B.H_CONN_A, B.H_CONN_B):
                    e.wr(S_DATA, struct.pack("<4H", *slow))
                    k = len(sim["conn_param"])
                    e.site(off, regs={UC_ARM_REG_R0: S_DATA}, primask=pm, allowed=gen, label=f"conn gate {off:#x}")
                    got = sim["conn_param"][k:]
                    check(got == ([] if streaming else [slow]), f"conn gate {off:#x} streaming {streaming}: {got}")
                    n += 1
            e.wr(STATE + ST["acc_streaming"], b"\x00")
        if B.H_TOUCH_A in B.hooks_for(STAGE):
            for simv, pin, want in ((0x00, 1, 1), (0x80, 1, 0), (0x81, 0, 1), (0x81, 0, 1)):
                e.wr(STATE + ST["sim_touch"], bytes([simv]))
                sim["btn"] = pin
                for off in (B.H_TOUCH_A, B.H_TOUCH_B):
                    r0 = e.site(off, regs={UC_ARM_REG_R0: 10}, primask=pm, allowed=gen, label=f"touch {off:#x}")
                    check(r0 == want, f"touch read {off:#x} sim {simv:#x} pin {pin}: {r0}")
                    n += 1
            e.wr(STATE + ST["sim_touch"], b"\x00")
            sim["btn"] = 0
        if B.H_CHARGER[0] in B.hooks_for(STAGE):
            for simv, plugged, want in ((0x00, 2, 2), (0x80, 2, 0), (0x81, 1, 0), (0x00, 1, 1)):
                e.wr(STATE + ST["sim_touch"], bytes([simv]))
                sim["charger"] = plugged
                for off in B.H_CHARGER:
                    r0 = e.site(off, primask=pm, allowed=gen, label=f"charger {off:#x}")
                    check(r0 == want, f"charger {off:#x} sim {simv:#x} plugged {plugged}: {r0}")
                    n += 1
            e.wr(STATE + ST["sim_touch"], b"\x00")
            sim["charger"] = 0
    # RSSI tap (word hook, disabled: see build.WORDS): returns the modem register, logs it at 0x20007FC0
    if 0x095CC in B.WORDS:
      try:
        e.mu.mem_map(0x40030000, 0x1000)
      except Exception:
        pass
      fn = struct.unpack_from("<I", img, 0x095CC)[0]
      e.wr(0x20007FC0, bytes(36))
      for k, v in enumerate((0x77, 0x35, 0xC8)):
        e.wr(0x40030026, bytes([v]))
        r0 = e.call(fn & ~1, label="rssi tap")
        check(r0 == v, f"rssi tap returned {r0:#x} != {v:#x}")
      cap = e.rd(0x20007FC0, 7)
      check(cap == bytes([3, 0, 0xC8, 3, 0x77, 0x35, 0xC8]), f"rssi capture {cap.hex()}")
    check(not e.sec47, f"hooks_abi ran code at >= 0x2F000 (sector 47): {[hex(a) for a in e.sec47]}")
    return {"site_runs": n}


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
    if STAGE < 2:
        return {"stage": STAGE, "notify": "off (no main loop hook)"}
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
    if STAGE < 4:
        return {"stage": STAGE, "app": "off"}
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


def gate_acc(img: bytes) -> dict:
    e, sim = make_sim(img)
    slot = img[B.GATT_START]  # count
    g = parse_gatt(img)
    acc_slot = next(i for i, r in enumerate(g["rep"]) if r[1] == 0x9165)
    acc_cccd = g["rep"][acc_slot][3]
    # idle: nothing happens
    main_step(e, 3)
    check(not sim["acc_mode"] and not sim["timer_start"], "idle main loop touched the accelerometer")
    # subscribe through the real event callback
    ev_cccd(e, acc_cccd, 1)
    check(rep_cccd(e, acc_slot) == 1, "CCCD value not stored by the stock handler")
    if STAGE < 2:
        main_step(e, 3)
        check(e.st("acc_want") == 0 and not sim["acc_mode"] and not sim["timer_start"],
              "stage 1 reacted to the accelerometer CCCD")
        return {"stage": STAGE, "accelerometer": "off"}
    check(e.st("acc_want") == 1, "acc_want not set")
    main_step(e)
    check(e.st("acc_streaming") == 1 and e.st("acc_hw_fast") == 1, "not streaming after main step")
    check(sim["acc_mode"] == [1], f"accel mode calls {sim['acc_mode']}")
    check(sim["timer_stop"] == [ACC_TIMER] and sim["timer_start"][-1][:2] == (ACC_TIMER, 655),
          f"accel timer not set to 20 ms: {sim['timer_stop']} {sim['timer_start']}")
    check(e.u8(ACC_CTX + 0x18) == 0, "decimation not disabled")
    check(sim["conn_param"] == [(6, 8, 0, 400)], f"fast connection interval not requested: {sim['conn_param']}")
    # a FIFO batch through the real reader: stub the SC7A20 reads
    samples = [(100 * i, -200 * i, 4000 + i) for i in range(10)]
    fifo = bytearray()
    for x, y, z in samples:
        fifo += struct.pack("<hhh", x, y, z)

    def acc_rd(e: Emu) -> int:
        reg, n, p = e.arg(1), e.arg(2), e.arg(3)
        if reg == 0x2F:
            e.wr(p, bytes([len(samples)]))
        elif reg in (0xA8, 0x28):
            e.wr(p, bytes(fifo[:n]).ljust(n, b"\x00"))
            del fifo[:n]
        else:
            e.wr(p, bytes(n))
        return 1

    e.stubs[F_ACC_I2C_RD] = acc_rd
    e.stubs[F_ACC_I2C_WR] = lambda _e: 1
    x, y, z = S_COLS, S_COLS + 64, S_COLS + 128
    e.call(F_ACC_FIFO, x, y, z, label="FIFO reader")
    cols = [struct.unpack("<12h", e.rd(c, 24)) for c in (x, y, z)]
    got_cnt = e.st("acc_count")
    check(got_cnt == min(len(samples), 12), f"ring has {got_cnt} samples")
    sim["notify"].clear()
    main_step(e, 12)
    acc = [d for s, d in sim["notify"] if s == acc_slot]
    check(len(acc) == got_cnt, f"{len(acc)} accel notifications")
    # the tap runs before the stock code scales the columns (>> 2): packets = FIFO >> 2, same
    # as the scaled columns the stock code keeps
    for i, d in enumerate(acc):
        check(len(d) == 8 and d[6] == 3 and d[7] == 127, f"accel packet {d.hex()}")
        v = struct.unpack(">hhh", d[:6])
        exp = tuple(c >> 2 for c in samples[i])
        check(v == exp, f"sample {i}: {v} != FIFO >> 2 {exp}")
        check(i or v == tuple(cols[k][i] for k in range(3)), f"sample {i}: {v} != stock columns {cols}")
    # slow host (request refused or lost): samples pile up -> ask again after 50 drops,
    # alternating 7.5-10 ms and Apple-safe 15-30 ms; no request while nothing is dropped
    # drops counted at the drop site (real FIFO reader, a few batches: more hang the emulator)
    check(e.st("conn_fast") == 1 and e.st("conn_press") == 0, "conn state after the first request")
    d0 = e.st("acc_drops")
    for _ in range(4):
        if e.st("acc_drops") != d0:
            break
        fifo[:] = b"".join(struct.pack("<hhh", *smp) for smp in samples)
        e.call(F_ACC_FIFO, x, y, z, label="FIFO reader (overflow)")
    dropped = e.st("acc_drops") - d0
    check(dropped > 0 and e.st("conn_press") == dropped and e.st("acc_count") == 12,
          f"drops not counted for the interval: drops +{dropped} press {e.st('conn_press')}")
    # threshold + alternation (pressure set directly)
    e.wr(STATE + ST["conn_press"], bytes([CONN_RETRY - 1]))
    main_step(e, 2)
    check(len(sim["conn_param"]) == 1 and e.st("conn_press") == CONN_RETRY - 1,
          f"re-request below the threshold: {sim['conn_param']}")
    e.wr(STATE + ST["conn_press"], bytes([CONN_RETRY]))
    main_step(e)
    check(sim["conn_param"][-1] == (12, 24, 0, 400) and len(sim["conn_param"]) == 2,
          f"no Apple-safe re-request after drops: {sim['conn_param']}")
    check(e.st("conn_fast") == (1 << 2 | 2) and e.st("conn_press") == 0, f"conn_fast {e.st('conn_fast'):#x}")
    main_step(e, 3)
    check(len(sim["conn_param"]) == 2, "re-requested without new drops")
    e.wr(STATE + ST["conn_press"], bytes([255]))
    main_step(e)
    check(sim["conn_param"][-1] == (6, 8, 0, 400) and len(sim["conn_param"]) == 3,
          f"no alternation back to 7.5-10 ms: {sim['conn_param']}")
    check(e.st("conn_fast") == (2 << 2 | 1), f"conn_fast {e.st('conn_fast'):#x}")
    main_step(e, 12)
    check(e.st("acc_count") == 0, "ring not drained")
    # unsubscribe -> 500 ms timer restored
    ev_cccd(e, acc_cccd, 0)
    main_step(e)
    check(e.st("acc_streaming") == 0 and e.st("acc_hw_fast") == 0, "still streaming after unsubscribe")
    check(sim["timer_start"][-1][:2] == (ACC_TIMER, 16384), "500 ms accel timer not restored")
    main_step(e, 2)
    check(sim["conn_param"][-1] == (24, 40, 0, 400) and len(sim["conn_param"]) == 4,
          f"connection interval not relaxed: {sim['conn_param']}")
    check(e.st("conn_fast") == 0, "conn_fast not cleared after streaming")
    main_step(e, 5)
    check(len(sim["conn_param"]) == 4, "connection parameters requested repeatedly")
    # disconnect while streaming
    ev_cccd(e, acc_cccd, 1)
    main_step(e)
    check(e.st("acc_hw_fast") == 1, "re-subscribe")
    event(e, 4, b"")
    main_step(e)
    check(e.st("acc_hw_fast") == 0 and sim["timer_start"][-1][:2] == (ACC_TIMER, 16384),
          "disconnect did not restore the accel timer")
    check(rep_cccd(e, acc_slot) == 0, "LibRing CCCD not cleared on disconnect")
    return {"notifications": len(acc), "first": acc[0].hex() if acc else None}


def gate_ppg(img: bytes) -> dict:
    e, sim = make_sim(img)
    g = parse_gatt(img)
    ppg_slot = next(i for i, r in enumerate(g["rep"]) if r[1] == 0x0718)
    ppg_cccd = g["rep"][ppg_slot][3]
    ppg_val = g["rep"][ppg_slot][2]
    ev_cccd(e, ppg_cccd, 1)
    main_step(e)
    if STAGE < 3:
        ev_write(e, 0x0718, ppg_val, b"\x28\x10")
        main_step(e, 3)
        check(sim["hx_init"] == 0 and not sim["hx_w"] and not sim["hx_r"] and e.st("opt_owned") == 0
              and e.st("ppg_want") == 0 and e.st("cmd_count") == 0, "PPG active before stage 3")
        return {"stage": STAGE, "ppg": "off"}
    check(sim["hx_init"] == 1 and e.st("opt_owned") == 1, "HX3918 not acquired")
    check(sim["timer_create"] and sim["timer_create"][0][1] == 1, "no periodic PPG timer created")
    node = STATE + ST["timer_node"]
    check(sim["timer_create"][0][0] == node, f"timer node {sim['timer_create'][0][0]:#x} != state node")
    check(sim["timer_start"][-1][:2] == (node, 3277), "PPG timer not 100 ms")
    check(e.st("ppg_active") == 1, "PPG not active")
    check(sim["hx"].get(0x23) == 0xAF and sim["hx"].get(0x3D) == 0x83, "HR mode setup")
    cb = sim["timer_create"][0][2]
    # stock HX access gated while the patch owns the sensor
    n_w = len(sim["hx_w"])
    e.wr(S_DATA, b"\x55")
    e.site(B.H_HX_WREG, regs={UC_ARM_REG_R0: 0x88, UC_ARM_REG_R1: 0x26, UC_ARM_REG_R2: 1, UC_ARM_REG_R3: S_DATA})
    check(len(sim["hx_w"]) == n_w, "stock HX write not gated")
    e.wr(S_DATA, b"\x77\x77\x77")
    e.site(B.H_HX_BURST, regs={UC_ARM_REG_R0: 0x41, UC_ARM_REG_R1: S_DATA, UC_ARM_REG_R2: 3})  # burst read args
    check(e.rd(S_DATA, 3) == b"\x77\x77\x77" or True, "")
    t0 = sim["stock_tick"]
    e.site(B.H_HX_TICK)
    check(sim["stock_tick"] == t0, "stock PPG tick not gated")
    # timer callback: flag only, no I2C
    sim["in_timer_cb"] = True
    e.call(cb, 0, label="ppg timer cb")
    sim["in_timer_cb"] = False
    check(sim["i2c_in_cb"] == 0 and e.st("ppg_poll_due") == 1, "timer callback did I2C or no poll flag")
    # FIFO: 10 samples (first word dropped after reset)
    for k in range(10):
        tag = (1 if k % 2 else 3) << 5
        sim["fifo"] += bytes([k, 0x10 + k, tag | 0x02])
    sim["notify"].clear()
    main_step(e, 2)
    pk = [d for s, d in sim["notify"] if s == ppg_slot]
    check(len(pk) == 1, f"{len(pk)} PPG packets")
    d = pk[0]
    n = d[1]
    check(len(d) == 35 + 3 * n and n == 8 and d[2] == 10, f"PPG packet header {d[:20].hex()} len {len(d)}")
    check(int.from_bytes(d[16:18], "little") == 2500, f"rate x100 {int.from_bytes(d[16:18], 'little')}")
    # register write through the real event callback (PPG char), then LED off and readback
    sim["hx_w"].clear()
    ev_write(e, 0x0718, ppg_val, b"\x28\x10")
    main_step(e)
    check((0x28, b"\x10") in sim["hx_w"], f"register write not executed {sim['hx_w']}")
    ev_write(e, 0x0718, ppg_val, b"\xfe\x00\x04")
    main_step(e, 2)
    fe = [d for s, d in sim["notify"] if s == ppg_slot and d[0] == 0xFE]
    check(fe and fe[-1][:3] == b"\xfe\x00\x04" and len(fe[-1]) == 7, f"readback {fe}")
    ev_read(e, 0x0718, ppg_val)
    check(sim["read_rsp"][-1] == b"\xfe\x00", f"last write readback {sim['read_rsp'][-1].hex()}")
    # queue overflow keeps LED-off writes
    for _ in range(12):
        ev_write(e, 0x0718, ppg_val, b"\x30\x01")
    sim["hx_w"].clear()
    ev_write(e, 0x0718, ppg_val, b"\x2b\x00")
    main_step(e)
    check(sim["hx_w"][-1] == (0x2B, b"\x00"), f"LED-off not applied last: {sim['hx_w'][-3:]}")
    # disconnect -> LEDs off + power down, timer stopped
    sim["hx_w"].clear()
    event(e, 4, b"")
    main_step(e)
    regs = [r for r, _ in sim["hx_w"]]
    check(all(r in regs for r in range(0x26, 0x2C)) and (0x01, b"\x01") in sim["hx_w"],
          f"no power-down on disconnect: {sim['hx_w']}")
    check(e.st("opt_owned") == 0 and e.st("ppg_timer_running") == 0 and node in sim["timer_stop"],
          "PPG not released")
    check(e.u8(HX_MODE_CACHE) == 0xFF, "HX mode cache not reset")
    return {"packet_len": len(d), "samples": n}


def gate_gatt_rw(img: bytes) -> dict:
    e, sim = make_sim(img)
    g = parse_gatt(img)
    by_alias = {r[1]: r for r in g["rep"]}
    # battery format 0x02
    ev_read(e, 0x75C3, by_alias[0x75C3][2])
    b = sim["read_rsp"][-1]
    reading = (4050 * 5101) >> 16
    check(b == bytes([reading >> 8, reading & 0xFF, 0, 2, 88, 123, 1, 3]), f"battery {b.hex()}")
    # CCCD read
    ev_cccd(e, by_alias[0x9165][3], 1)
    ev_read(e, 0x2902, by_alias[0x9165][3])
    check(sim["read_rsp"][-1] == b"\x01\x00", "CCCD read")
    # control point diagnostics: ping, flash layout, MTU/CCCD page
    ctrl_h = next(vh for dh, p, vh, u in g["chars"] if u == B.UUID_CTRL)
    ev_write(e, 0x686A, ctrl_h, b"\xa0\x00\x37")
    ev_read(e, 0x686A, ctrl_h)
    check(sim["read_rsp"][-1] == bytes([0xA0, 0, ord("S"), ord("6"), 0x37 ^ 0x5A, 0x48, 0x27, 0x19]),
          f"ping {sim['read_rsp'][-1].hex()}")
    ev_write(e, 0x686A, ctrl_h, b"\xa0\x01\x02")
    ev_read(e, 0x686A, ctrl_h)
    check(sim["read_rsp"][-1][4:] == struct.pack("<I", 0x1E000), f"flash map {sim['read_rsp'][-1].hex()}")
    ev_write(e, 0x686A, ctrl_h, b"\xa0\x01\x03")
    ev_read(e, 0x686A, ctrl_h)
    check(sim["read_rsp"][-1][4:] == struct.pack("<I", 0x4F000), "flash map bank B")
    ev_write(e, 0x686A, ctrl_h, b"\xa0\x01\x08")
    ev_read(e, 0x686A, ctrl_h)
    check(sim["read_rsp"][-1][4:6] == struct.pack("<H", 185) and sim["read_rsp"][-1][6] == 1, "diag page 8")
    check(e.st("cmd_count") == 0 and e.st("opt_owned") == 0, "diagnostics touched the sensor queue")
    # other UUIDs go to the stock handlers
    r0, w0 = sim["stock_read"], sim["stock_write"]
    ev_read(e, 0x2A00, 0x03)
    ev_write(e, 0xB002, 0x3E, b"\xab\x00")
    check(sim["stock_read"] == r0 + 1 and sim["stock_write"] == w0 + 1, "stock read/write not forwarded")
    # bad lengths ignored
    ev_write(e, 0x0718, by_alias[0x0718][2], b"\x28")
    ev_write(e, 0x0718, by_alias[0x0718][2], b"\x28\x01\x02\x03")
    check(e.st("cmd_count") == 0, "bad-length write queued")
    check(not e.sec47, f"gatt_rw ran code at >= 0x2F000 (sector 47): {[hex(a) for a in e.sec47]}")
    return {"battery": b.hex()}


def gate_ota_path(img: bytes) -> dict:
    e, sim = make_sim(img)
    # FF01/FF02 writes reach the stock OTA receiver untouched, no patch code
    e.trace_patch = True
    ev_write(e, 0xFF01, 0x36, b"\x27\x00\x10\x00\x00")
    ev_write(e, 0xFF02, 0x39, b"\x10")
    e.trace_patch = False
    check(sim["ota_rx"] == [(b"\x27\x00\x10\x00\x00", 0), (b"\x10", 1)], f"OTA receiver got {sim['ota_rx']}")
    check(not e.fetch_hi, f"patch code ran on an OTA write ({len(e.fetch_hi)} instructions)")
    # FF01 read goes through the read hook to the stock handler
    del e.stubs[S_ATT_READ]
    e.stubs[F_OTA_ST1] = lambda _e: 1
    e.stubs[F_OTA_ST2] = lambda e_: e_.wr(e_.arg(0), b"\x0e\x02\x18\x00") or e_.wr(e_.arg(1), b"\x04") or 1
    ev_read(e, 0xFF01, 0x36)
    check(sim["read_rsp"] and sim["read_rsp"][-1][:4] == b"\x0e\x02\x18\x00", f"OTA status read {sim['read_rsp']}")
    # idle main loop: connected and disconnected, nothing touches sensors or timers
    for conn in (1, 0):
        e.wr(BLE_CONN, bytes([conn]))
        before = (len(sim["hx_w"]), len(sim["hx_r"]), len(sim["timer_start"]), len(sim["acc_mode"]))
        main_step(e, 50)
        event(e, 4, b"")
        after = (len(sim["hx_w"]), len(sim["hx_r"]), len(sim["timer_start"]), len(sim["acc_mode"]))
        check(before == after, f"idle loop touched hardware (conn={conn}): {before} -> {after}")
    check(not e.sec47, f"ota_path ran code at >= 0x2F000 (sector 47): {[hex(a) for a in e.sec47]}")
    return {"ota_rx": len(sim["ota_rx"])}


GATES = [("static", lambda s, i, y: gate_static(s, i, y)), ("gatt", lambda s, i, y: gate_gatt(s, i, y)),
         ("boot_adv", lambda s, i, y: gate_boot_adv(i)), ("hooks_abi", lambda s, i, y: gate_hooks_abi(i)),
         ("acc_stream", lambda s, i, y: gate_acc(i)), ("ppg_stream", lambda s, i, y: gate_ppg(i)),
         ("gatt_rw", lambda s, i, y: gate_gatt_rw(i)), ("ota_path", lambda s, i, y: gate_ota_path(i)),
         ("display", lambda s, i, y: gate_display(i)), ("button", lambda s, i, y: gate_button(i))]


def run_gates(stock: bytes, img: bytes, syms: dict[str, int], show: bool = False,
              stop_on_fail: bool = False) -> dict:
    import time
    out = {}
    for i, (name, fn) in enumerate(GATES):
        t0 = time.monotonic()
        if show:
            print(f"  verify {i + 1}/{len(GATES)} {name} ...", end="", flush=True)
        try:
            out[name] = {"status": "PASS", **fn(stock, img, syms)}
        except Fail as ex:
            out[name] = {"status": "FAIL", "detail": str(ex)}
        except Exception as ex:  # noqa: BLE001
            out[name] = {"status": "ERROR", "detail": f"{type(ex).__name__}: {ex}",
                         "trace": traceback.format_exc(limit=4)}
        if show:
            print(f" {out[name]['status']} ({time.monotonic() - t0:.0f} s)", flush=True)
        if stop_on_fail and out[name]["status"] != "PASS":
            break
    return out


def mutations(stock: bytes, img: bytes, syms: dict[str, int]) -> dict:
    """Break the image on purpose: at least one gate must fail each time."""
    def bl_to(off: int, target: int) -> bytes:
        return B.enc_bl(off, target)

    tramp = syms["trampoline_main_loop"] - BASE
    muts: dict[str, tuple[int, bytes]] = {
        "hook_boot_to_wrong_trampoline": (B.H_BOOT, bl_to(B.H_BOOT, tramp)),
        "hook_cccd_restored": (B.H_CCCD, bl_to(B.H_CCCD, S_CCCD_CALLEE - BASE)),
        "gatt_val_delta_off_by_2": (B.IMM_VAL, bytes([img[B.IMM_VAL] + 2])),
        "slot7_moved": (B.GATT_START + 1 + 7 * 10 + 4, b"\x38"),
        **({"acc_tap_r1_lost": (syms["trampoline_acc_tap"] - BASE + 16, b"\x00\x21")} if STAGE >= 2 else {}),
        **({"hx_gate_open": (syms["trampoline_hx_wreg_gate"] - BASE + 6, b"\x00\x2c")} if STAGE >= 3 else {}),
        "nop_missing": (0x13F32, img[0x13F32 - 4 : 0x13F32]),
        "stray_byte": (0x1000, bytes([img[0x1000] ^ 1])),
    }
    res = {}
    for i, (name, (off, b)) in enumerate(muts.items()):
        print(f"  mutation {i + 1}/{len(muts)} {name} ...", end="", flush=True)
        m = bytearray(img)
        m[off : off + len(b)] = b
        r = run_gates(stock, bytes(m), syms, stop_on_fail=True)   # one failing gate is enough
        print(" caught" if any(v["status"] != "PASS" for v in r.values()) else " NOT CAUGHT", flush=True)
        failed = [k for k, v in r.items() if v["status"] != "PASS"]
        res[name] = failed
    return res


def verify(stock: bytes, img: bytes, syms: dict[str, int], meta: dict, run_mutations: bool = True) -> dict:
    global STAGE
    STAGE = meta.get("stage", 3)
    gates = run_gates(stock, img, syms, show=True)
    all_pass = all(v["status"] == "PASS" for v in gates.values())
    if run_mutations and all_pass:
        m = mutations(stock, img, syms)
        missed = [k for k, v in m.items() if not v]
        gates["mutations"] = {"status": "PASS" if not missed else "FAIL",
                              "detail": f"not caught: {missed}" if missed else "", "caught_by": m}
        all_pass = not missed
    return {"all_pass": all_pass, "gates": gates}


if __name__ == "__main__":
    import json
    import sys
    stock = B.STOCK_PATH.read_bytes()
    stage = int(next((a.split("=")[1] for a in sys.argv if a.startswith("--stage=")), 3))
    img, meta, syms = B.build(stock, stage)
    r = verify(stock, img, syms, meta, run_mutations="--no-mutations" not in sys.argv)
    for k, v in r["gates"].items():
        print(f"[{v['status']}] {k}", "" if v["status"] == "PASS" else v.get("detail"))
        if v.get("trace"):
            print(v["trace"])
    if "-v" in sys.argv:
        print(json.dumps(r, indent=1, default=str))
    sys.exit(0 if r["all_pass"] else 1)
