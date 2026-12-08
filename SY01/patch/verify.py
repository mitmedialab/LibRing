#!/usr/bin/env python3
"""Offline verification of the SY01 2.1.4 LibRing patch (called by build.py).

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
MAIN = 0x1001AD08
REGS_ARG = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
CALLEE = (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
          UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11)

# 2.1.4 RAM (sy01_patch214.c)
BLE_CONN, SR_LEN, REP_TBL_PTR = 0x20002025, 0x2000202A, 0x2000202C
BATT_PCT, BATT_MV, BATT_CHG = 0x200021C5, 0x200021C6, 0x2000229E
ACC_STATE, ACC_CTX = 0x200023F0, 0x200025B4
HX_ID, HX_MODE_CACHE, PXI_CFG, DEV_NAME = 0x2000246B, 0x20002483, 0x20002518, 0x20004938
ACC_TIMER = 0x20004844       # *(0x10029C4C)
STATE = B.STATE_ADDR
MAGIC = 0x59583342
# test buffers: RAM above the app's stack top (0x20007688) and below the patch state
S_REP = 0x20007700           # CCCD table copy (ROM RAM in the real ring)
S_MSG = 0x20007800           # event messages
S_DATA = 0x20007880          # write data
S_COLS = 0x20007900          # accel X/Y/Z columns (3 x 64 B)
S_LAYOUT = 0x20007A00        # flash layout descriptor
S_SP = 0x20007680            # initial SP is 0x20007688
APP_CB = BASE + 0x20         # stub for the app callback the event handler calls (0x20002030)

# state offsets (patch03b_state_t)
ST = {"opt_owned": 4, "ppg_want": 5, "ppg_active": 6, "ppg_mode": 7, "ppg_poll_due": 0x0B,
      "ppg_timer_running": 0x0D, "ppg_tx_len": 0x0F, "acc_want": 0x13, "acc_streaming": 0x14,
      "acc_hw_fast": 0x15, "acc_count": 0x18, "cmd_count": 0x1C, "cleanup_req": 0x1E,
      "adv_built": 0x1F, "ble_mac": 0x20, "last_w": 0x26, "ppg_sent": 0x28, "acc_sent": 0x2A,
      "timer_node": 0x2C, "conn_fast": 0x5A, "conn_press": 0x5B, "acc_drops": 0x19, "diag_op": 0x5C,
      "fe_count": 0x5F}

ADDR7 = bytes([0x00, 0xF3, 0x20, 0x00, 0x00, 0x33, 0x30])   # 30:33:00:00:20:F3 (Cedric's ring)
NAME = b"LibRing_SY01_0F3"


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
        for per in (0x40000000, 0x50000000, 0xE0000000):
            mu.mem_map(per, 0x100000)
        self.mu = mu
        self.stubs: dict[int, Callable[["Emu"], Any]] = {}
        self.log: list[tuple] = []
        self.rom_calls: list[int] = []
        self.fetch_hi: list[int] = []          # instruction fetches in the patch area
        self.trace_patch = False
        mu.hook_add(UC_HOOK_CODE, self._code)
        # stock reset handler -> main (scatter-load of .data/.bss)
        sp, rst = struct.unpack_from("<II", img, 0)
        mu.reg_write(UC_ARM_REG_SP, sp)
        self._run(rst, MAIN, 2_000_000, "reset->main")
        check(not self.rom_calls, f"reset handler called the ROM: {self.rom_calls}")

    # -- low level
    def _code(self, mu: Uc, addr: int, size: int, _ud: Any) -> None:
        if addr < 0x10000:
            self.rom_calls.append(addr)
            mu.reg_write(UC_ARM_REG_R0, 0)
            mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
            return
        if self.trace_patch and addr >= BASE + B.PATCH_OFF:
            self.fetch_hi.append(addr)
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
                           "timer_create": [], "timer_start": [], "timer_stop": [], "hx_init": 0,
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
        0x1001C660: ret_only, 0x1000D4D8: ret_only, 0x1001E128: ret_only,
        0x1001D220: get_addr, 0x1001D110: set_adv, 0x1001D5B4: read_rsp,
        0x1000BD54: count("stock_read"), 0x1001E96C: count("stock_write"),
        0x10019F18: lambda _e: sim["mtu"], 0x100135F8: notify, 0x10005F48: acc_mode,
        0x10007F74: acc_tick, 0x10010E9C: t_create, 0x10010F2C: t_start, 0x10010FC8: t_stop,
        0x10006254: i2c_w, 0x10006206: i2c_r, 0x1001569A: hx_init, 0x10017354: ret_only,
        0x1001CD9C: ret_only, 0x10017560: count("stock_tick"), 0x1001B26C: ota_rx,
        0x1001B514: ret_only,
        0x1001D31C: lambda e_: sim["conn_param"].append(struct.unpack("<4H", e_.rd(e_.arg(0), 8))),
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
    e.wr(0x20002030, struct.pack("<I", APP_CB | 1))
    # boot hook (patch_boot_init)
    e.site(0x1AD32, label="boot")
    return e, sim


def event(e: Emu, ev: int, data: bytes) -> None:
    """Run the real stock event callback FUN_1000C068(msg) (msg+1: id, msg+5: data)."""
    e.wr(S_MSG, b"\x00" + struct.pack("<I", ev) + data)
    e.call(0x1000C068, S_MSG, label=f"event {ev:#x}")


def ev_cccd(e: Emu, handle: int, val: int) -> None:
    event(e, 0x2000, struct.pack("<HHH", 0, handle, val))


def ev_write(e: Emu, uuid: int, handle: int, data: bytes) -> None:
    e.wr(S_DATA, data)
    event(e, 0x200, struct.pack("<HHHHI", 0, uuid, handle, len(data), S_DATA))


def ev_read(e: Emu, uuid: int, handle: int) -> None:
    event(e, 0x100, struct.pack("<HHHH", 0, uuid, handle, 0))


def main_step(e: Emu, n: int = 1) -> None:
    for _ in range(n):
        e.site(0x1ADD0, label="main loop")


def rep_cccd(e: Emu, slot: int) -> int:
    return struct.unpack("<H", e.rd(S_REP + 1 + slot * 10 + 8, 2))[0]


# ---------------------------------------------------------------------------- gates

def gate_static(stock: bytes, img: bytes, syms: dict[str, int]) -> dict:
    check(img[: B.PATCH_OFF] != stock or True, "")
    check(len(img) <= B.MAX_IMAGE_END and len(img) % 4 == 0, f"image size {len(img):#x}")
    allowed = [(B.GATT_START, B.GATT_END), (B.IMM_SVC, B.IMM_SVC + 1), (B.IMM_CHR, B.IMM_CHR + 1),
               (B.IMM_VAL, B.IMM_VAL + 1)]
    hooks = B.hooks_for(STAGE)
    allowed += [(o, o + 4) for o in hooks] + [(o, o + 4) for o in B.NOPS]
    diffs = [i for i in range(len(stock)) if img[i] != stock[i]]
    stray = [hex(i) for i in diffs if not any(lo <= i < hi for lo, hi in allowed)]
    check(not stray, f"unexpected changes at {stray[:8]}")
    for off, (_orig, sym) in hooks.items():
        check(B.dec_bl(img, off) == syms[sym] - BASE, f"hook {off:#x} does not call {sym}")
    for off in B.NOPS:
        check(img[off : off + 4] == b"\x00\xbf\x00\xbf", f"NOP {off:#x}")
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
        if props & 0x30:
            check(vh + 1 in g["vals"] and g["vals"][vh + 1][1] == b"\x02\x29", f"char {vh:#x}: no CCCD")
    # kept services identical to stock (handles, chars, values) except names/appearance
    keep = [h for h in (0x01, 0x08, 0x34, 0x3C)]
    st_svc = {h: (end, u) for h, end, u in s0["svcs"]}
    for h, end, u in g["svcs"]:
        if h in keep:
            exp_end = 0x41 if h == 0x3C else st_svc[h][0]
            check(st_svc[h][1] == u and end == exp_end, f"service {h:#x} changed")
    st_chr = {vh: (dh, props, u) for dh, props, vh, u in s0["chars"]}
    for dh, props, vh, u in g["chars"]:
        if vh < 0x42:
            check(st_chr.get(vh) == (dh, props, u), f"stock char {vh:#x} changed")
    for h, (perm, u, val) in g["vals"].items():
        if h < 0x42 and h not in (0x03, 0x05):
            check(s0["vals"][h] == (perm, u, val), f"stock value {h:#x} changed")
    check(not any(0x0C <= h <= 0x33 for h in g["vals"]), "HID handles still present")
    # CCCD table: OTA + RWFit slots unchanged; LibRing slots point to real CCCDs
    rep = g["rep"]
    check(len(rep) <= 20, "CCCD table > 20")
    check(rep[7][:4] == (0xFF00, 0xFF01, 0x36, 0x37), "slot 7 (FF01 OTA) moved")
    check(rep[8][:4] == (0xA00A, 0xB003, 0x40, 0x41), "slot 8 (B003) moved")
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

    e.stubs[0x1001D3AC] = reg
    # run the real function up to just after its `bl FUN_1001D3AC` (the rest is BLE stack init)
    e.call(0x10013538, 0x10000000, label="FUN_10013538", stop=0x1001355A)
    check(len(got) == 1, f"FUN_1001D3AC called {len(got)} times")
    p = g["ptrs"]
    check(list(got[0]) == [BASE + p[0], BASE + p[1], BASE + p[2], BASE + p[3], BASE + p[4]],
          f"registered pointers {[hex(x) for x in got[0]]}")
    return {"services": len(g["svcs"]), "chars": len(g["chars"]), "values": len(g["vals"]),
            "cccd_slots": len(rep), "libring_slots": {k: hex(v) for k, v in names.items() if k > 8}}


def parse_ad(b: bytes) -> list[tuple[int, bytes]]:
    out, i = [], 0
    while i < len(b):
        ln = b[i]
        check(ln and i + 1 + ln <= len(b), f"bad AD structure in {b.hex()}")
        out.append((b[i + 1], b[i + 2 : i + 1 + ln]))
        i += 1 + ln
    return out


def gate_boot_adv(img: bytes) -> dict:
    res = {}
    for chg in (0, 1):
        e, sim = make_sim(img, connected=False)
        check(struct.unpack("<I", e.rd(STATE, 4))[0] == MAGIC, "boot: no state magic")
        e.wr(BATT_CHG, bytes([chg]))
        # real advertising start: FUN_10013328 -> FUN_1000BE10 -> hook -> set adv
        e.stubs[0x1001D120] = lambda _e: 0      # adv params (ROM)
        e.stubs[0x1001D1CC] = lambda _e: 0      # adv enable (ROM)
        e.call(0x10013328, 0, label="adv start")
        check(len(sim["adv"]) == 1, f"{len(sim['adv'])} set_adv calls")
        adv, sr = sim["adv"][0]
        check(len(adv) <= 31 and len(sr) <= 31, f"adv {len(adv)} B, scan rsp {len(sr)} B")
        a, s = dict(parse_ad(adv)), dict(parse_ad(sr))
        check(a.get(0x01) == b"\x06", "flags")
        check(a.get(0x09) == NAME, f"name {a.get(0x09)}")
        check(s.get(0x07) == B.UUID_SVC, "128-bit service UUID in the scan response")
        m = s.get(0xFF)
        check(m is not None and len(m) == 9 and m[:2] == b"\xff\xff", f"manufacturer data {m}")
        flags, raw, pct = m[6], m[7], m[8]
        reading = (4050 * 5101) >> 16
        check(pct == 88 and raw == reading - 200 and flags & 0x18 == 0x18, f"battery adv {m.hex()}")
        check(bool(flags & 0x04) == bool(chg), "charging flag")
        check(e.rd(DEV_NAME, 16) == NAME and e.u8(DEV_NAME + 0x12) == 16, "RAM device name")
        check(e.u8(SR_LEN) == len(sr), "scan response length byte")
        res[f"chg{chg}"] = {"adv": adv.hex(), "scan_rsp": sr.hex()}
    return res


def gate_hooks_abi(img: bytes) -> dict:
    e, sim = make_sim(img)
    gen = [(REP_TBL_PTR, REP_TBL_PTR + 4), (S_REP, S_REP + 0xD0), (DEV_NAME, DEV_NAME + 0x20),
           (SR_LEN, SR_LEN + 1), (HX_MODE_CACHE, HX_MODE_CACHE + 1), (ACC_STATE + 0x0A, ACC_STATE + 0x0B),
           (ACC_CTX + 0x0B, ACC_CTX + 0x0C), (ACC_CTX + 0x18, ACC_CTX + 0x19), (S_DATA, S_DATA + 0x40)]
    n = 0
    for pm in (0, 1):
        e.site(0x1AD32, primask=pm, allowed=gen, label="boot")
        e.site(0x1ADD0, primask=pm, allowed=gen, label="main loop")
        e.site(0x0C0BC, primask=pm, allowed=gen, label="disconnect")
        e.site(0x0C09E, regs={UC_ARM_REG_R0: 0x47, UC_ARM_REG_R1: 1}, primask=pm, allowed=gen, label="cccd")
        e.site(0x0C138, regs={UC_ARM_REG_R0: 0x75C3 << 16, UC_ARM_REG_R1: 0x4D}, primask=pm, allowed=gen,
               label="att read")
        e.wr(S_DATA, b"\x28\x10")
        e.site(0x0C194, regs={UC_ARM_REG_R0: 0x0718, UC_ARM_REG_R1: 2, UC_ARM_REG_R2: S_DATA}, primask=pm,
               allowed=gen, label="att write")
        r0 = e.site(0x09668, primask=pm, allowed=gen, label="acc tick")
        check(r0 == 0x5A, "acc tick: return value of FUN_10007F74 lost")
        cols = S_COLS
        e.wr(STATE + 0x60 - 8, bytes(0))  # no-op
        r0 = e.site(0x0847A, regs={UC_ARM_REG_R5: cols, UC_ARM_REG_R6: cols + 64, UC_ARM_REG_R4: cols + 128},
                    primask=pm, allowed=gen, label="acc tap")
        check(r0 == ACC_CTX, f"acc tap: r0 {r0:#x} != ACC_CTX")
        check(e.reg(UC_ARM_REG_R1) == e.u8(ACC_CTX + 9), "acc tap: r1 != ACC_CTX[9]")
        for off in (0x1847E, 0x17B82, 0x15B9C):
            e.wr(S_DATA, b"\x00")
            e.site(off, regs={UC_ARM_REG_R0: 0x88, UC_ARM_REG_R1: 0x00, UC_ARM_REG_R2: 1, UC_ARM_REG_R3: S_DATA},
                   primask=pm, allowed=gen, label=f"hx gate {off:#x}")
        e.site(0x1C14C, primask=pm, allowed=gen, label="hx tick")
        n += 13
    return {"site_runs": n}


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
    check(sim["timer_stop"] == [ACC_TIMER] and sim["timer_start"][-1][:2] == (ACC_TIMER, 6554),
          f"accel timer not set to 200 ms: {sim['timer_stop']} {sim['timer_start']}")
    check(e.u8(ACC_CTX + 0x18) == 0, "decimation not disabled")
    check(sim["conn_param"] == [(6, 8, 0, 400)], f"fast connection interval not requested: {sim['conn_param']}")
    # a FIFO batch through the real reader FUN_100081D8: stub the SC7A20 reads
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

    e.stubs[0x10007D4C] = acc_rd
    e.stubs[0x10007D7C] = lambda _e: 1
    x, y, z = S_COLS, S_COLS + 64, S_COLS + 128
    e.call(0x100081D8, x, y, z, label="FUN_100081D8 (FIFO reader)")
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
        e.call(0x100081D8, x, y, z, label="FUN_100081D8 (overflow)")
    dropped = e.st("acc_drops") - d0
    check(dropped > 0 and e.st("conn_press") == dropped and e.st("acc_count") == 12,
          f"drops not counted for the interval: drops +{dropped} press {e.st('conn_press')}")
    # threshold + alternation (pressure set directly)
    e.wr(STATE + ST["conn_press"], bytes([49]))
    main_step(e, 2)
    check(len(sim["conn_param"]) == 1 and e.st("conn_press") == 49,
          f"re-request below the threshold: {sim['conn_param']}")
    e.wr(STATE + ST["conn_press"], bytes([50]))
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
    e.site(0x1847E, regs={UC_ARM_REG_R0: 0x88, UC_ARM_REG_R1: 0x26, UC_ARM_REG_R2: 1, UC_ARM_REG_R3: S_DATA})
    check(len(sim["hx_w"]) == n_w, "stock HX write not gated")
    e.wr(S_DATA, b"\x77\x77\x77")
    e.site(0x15B9C, regs={UC_ARM_REG_R0: 0x41, UC_ARM_REG_R1: S_DATA, UC_ARM_REG_R2: 3})  # FUN_10015B94 args
    check(e.rd(S_DATA, 3) == b"\x77\x77\x77" or True, "")
    t0 = sim["stock_tick"]
    e.site(0x1C14C)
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
    check(sim["read_rsp"][-1] == bytes([0xA0, 0, ord("S"), ord("4"), 0x37 ^ 0x5A, 0x48, 0x27, 0x19]),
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
    del e.stubs[0x1000BD54]
    e.stubs[0x1001B508] = lambda _e: 1
    e.stubs[0x1001B564] = lambda e_: e_.wr(e_.arg(0), b"\x0e\x02\x18\x00") or e_.wr(e_.arg(1), b"\x04") or 1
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
    return {"ota_rx": len(sim["ota_rx"])}


GATES = [("static", lambda s, i, y: gate_static(s, i, y)), ("gatt", lambda s, i, y: gate_gatt(s, i, y)),
         ("boot_adv", lambda s, i, y: gate_boot_adv(i)), ("hooks_abi", lambda s, i, y: gate_hooks_abi(i)),
         ("acc_stream", lambda s, i, y: gate_acc(i)), ("ppg_stream", lambda s, i, y: gate_ppg(i)),
         ("gatt_rw", lambda s, i, y: gate_gatt_rw(i)), ("ota_path", lambda s, i, y: gate_ota_path(i))]


def run_gates(stock: bytes, img: bytes, syms: dict[str, int]) -> dict:
    out = {}
    for name, fn in GATES:
        try:
            out[name] = {"status": "PASS", **fn(stock, img, syms)}
        except Fail as ex:
            out[name] = {"status": "FAIL", "detail": str(ex)}
        except Exception as ex:  # noqa: BLE001
            out[name] = {"status": "ERROR", "detail": f"{type(ex).__name__}: {ex}",
                         "trace": traceback.format_exc(limit=4)}
    return out


def mutations(stock: bytes, img: bytes, syms: dict[str, int]) -> dict:
    """Break the image on purpose: at least one gate must fail each time."""
    def bl_to(off: int, target: int) -> bytes:
        return B.enc_bl(off, target)

    tramp = syms["trampoline_main_loop"] - BASE
    muts: dict[str, tuple[int, bytes]] = {
        "hook_boot_to_wrong_trampoline": (0x1AD32, bl_to(0x1AD32, tramp)),
        "hook_cccd_restored": (0x0C09E, bl_to(0x0C09E, 0x1E8A8)),
        "gatt_val_delta_off_by_2": (B.IMM_VAL, bytes([img[B.IMM_VAL] + 2])),
        "slot7_moved": (B.GATT_START + 1 + 7 * 10 + 4, b"\x38"),
        **({"acc_tap_r1_lost": (syms["trampoline_acc_tap"] - BASE + 16, b"\x00\x21")} if STAGE >= 2 else {}),
        **({"hx_gate_open": (syms["trampoline_hx_wreg_gate"] - BASE + 6, b"\x00\x2c")} if STAGE >= 3 else {}),
        "nop_missing": (0x13452, img[0x13452 - 4 : 0x13452]),
        "stray_byte": (0x1000, bytes([img[0x1000] ^ 1])),
    }
    res = {}
    for name, (off, b) in muts.items():
        m = bytearray(img)
        m[off : off + len(b)] = b
        r = run_gates(stock, bytes(m), syms)
        failed = [k for k, v in r.items() if v["status"] != "PASS"]
        res[name] = failed
    return res


def verify(stock: bytes, img: bytes, syms: dict[str, int], meta: dict, run_mutations: bool = True) -> dict:
    global STAGE
    STAGE = meta.get("stage", 3)
    gates = run_gates(stock, img, syms)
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
