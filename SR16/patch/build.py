#!/usr/bin/env python3
"""Build the LibRing patch for the SR16 stock firmware 30380000 2.5.5 (SY14V10).

Port of SY01/patch (2.1.4), itself a port of the 2.5.9 "patch03b" from
@yuxiangcheng2002's private repo: every address re-resolved for SR16 2.5.5
(../re/address_map.md, ../tools/fwmatch.py). The GATT table is the 2.5.9 one: the 0x0BC0
vendor service (handles 0x42-0x47, CCCD slot 9) is kept, LibRing starts at 0x48.

    python3 build.py            # build + offline verification (verify.py), then write build/
    python3 build.py --no-verify

Steps:
  1. Check the stock image (sha256).
  2. Build the 5 GATT tables (LibRing service, HID removed) in place of the stock ones
     (0x2B128..0x2B5C3), and the C defines (handles, CCCD slots, 16-bit UUID aliases).
  3. Compile sr16_patch255.c (clang, Thumb-1, -Oz), link it at the end of the image
     (0x2DAD8), check the original bytes of every hook site, write the BLs and the NOPs.
  4. verify.py (Unicorn): static diff, GATT parse, boot/advertising, hook ABI, streams, OTA path.
  5. Only if everything passes: write build/sr16_libring_255_s<stage>.bin (+ .json report).

Needs clang with the ARM target (conda env "sy01-patch", see README.md) or CLANG=...
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
STOCK_PATH = HERE.parent / "stock_fw" / "SR16_30380000_V2.5.5.bin"
STOCK_SHA256 = "08debc19"  # prefix checked below; full digest printed in the report
STOCK_SIZE = 0x2DAD8
SRC_PATH = HERE / "sr16_patch255.c"
OUT_DIR = HERE / "build"
OUT_NAME = "sr16_libring_255"

BASE = 0x10000000
PATCH_OFF = STOCK_SIZE        # the patch is appended to the image
# Friend's layout (30330200 / 2.5.9, live): boot, advertising, GATT and FF01 OTA recovery code below
# 0x2F000 (sector 46); only on-demand sensor code (plain .text) may run on into sector 47, up to 0x30000.
# Banks are 0x31000 apart (A 0x1E000, B 0x4F000), so sector 48 stays free. verify.py checks that no
# instruction at >= 0x2F000 runs on the always-on paths (gate "sector47").
SEC46_END = 0x2F000
MAX_IMAGE_END = 0x30000
STATE_ADDR = 0x20007DC0       # 256 B scratch above the stack (probed free on 2.5.9, same ROM)
STATE_SIZE = 0x100
APP_ADDR = 0x20007EC0         # stage 4 app state, 256 B (still power-up noise on the live ring: never written)
APP_SIZE = 0x100

# GATT tables: stock region (CCCD table .. value terminator), see re/ble_gatt.md
GATT_START = 0x2B128
GATT_END = 0x2B5C3            # next: HID report map copy (read handler, handle 0x10: removed)
GATT_BASE_LITERAL = 0x14140   # literal 0x1002B128 loaded by FUN_10014088
IMM_SVC = 0x14094             # adds r0,#0x70   (services = base + imm)
IMM_INC = 0x14098             # subs r0,#0x0B   (includes = services - 11, unchanged)
IMM_CHR = 0x1409C             # adds r0,#0x41   (chars = includes + imm)
IMM_VAL = 0x140A0             # adds r0,#0xFA   (values = chars + imm)
IMM_ORIG = {IMM_SVC: b"\x70\x30", IMM_INC: b"\x0b\x38", IMM_CHR: b"\x41\x30", IMM_VAL: b"\xfa\x30"}
STOCK_DELTAS = (0x70, 0x0B, 0x41, 0xFA)

# Hook sites: offset -> (original BL target offset, or raw bytes; trampoline symbol)
# Stage (one feature at a time): which hooks each stage installs
# SR16 2.5.5 sites (SY01 2.1.4 site in the comment), see ../re/address_map.md
H_BOOT, H_ADV, H_READ, H_WRITE, H_LOOP, H_DISC, H_CCCD = 0x1C176, 0x0AA3A, 0x0ACD6, 0x0AD32, 0x1C224, 0x0AC48, 0x0AC2A
H_ACC_TICK, H_ACC_TAP, H_HX_WREG, H_HX_RREG, H_HX_BURST, H_HX_TICK = 0x06370, 0x05766, 0x1965A, 0x18D12, 0x16D1C, 0x1D670
H_CONN_A, H_CONN_B = 0x0ACA4, 0x0F228   # SR16 only: stock slow-interval requests
H_TOUCH_A, H_TOUCH_B = 0x1976C, 0x2AFF8  # SR16 only: stock touch pin reads (simulated touch)
# SR16 only: the 6 calls of the charger detector 0x1001F6DC (ADC: 0 none, 1/2 plugged). During simulated
# touches it says "no charger": the stock unplug handling runs, full UI on the charger (camera tests).
# Hooking the 21 charge-state reads (0x1000E110) instead was not enough: the charger task 0x1000DB78
# redraws the charge page every tick while plugged and awake.
H_CHARGER = (0x0DB7A, 0x1AB1E, 0x1C5E6, 0x1C680, 0x1C6B8, 0x1C6E0)
# (SR16) display timer interrupt 0x10020F74: `bl 0x1001A660` (stock UI drawing + one cell scan).
# Stage 4 only: the app (app/main.c) scans the framebuffer itself while it owns the screen.
H_DISPLAY = 0x20F8A
STAGE_HOOKS = {
    1: (H_BOOT, H_ADV, H_READ, H_WRITE, H_DISC, H_CCCD),
    2: (H_BOOT, H_ADV, H_READ, H_WRITE, H_DISC, H_CCCD, H_LOOP, H_ACC_TICK, H_ACC_TAP, H_CONN_A, H_CONN_B,
        H_TOUCH_A, H_TOUCH_B) + H_CHARGER,
}
HOOKS = {
    H_DISPLAY: (0x1A660, "trampoline_display"),     # (SR16, stage 4) display refresh in the timer IRQ
    H_BOOT: (0x1DAB4, "trampoline_boot"),            # [0x1AD32] main(): before advertising starts
    H_ADV: (0x1E7EC, "trampoline_adv_set"),          # [0x0BEAE] adv build: set adv + scan rsp
    H_READ: (0x0A8C4, "trampoline_att_read"),        # [0x0C138] event 0x100 -> read handler
    H_WRITE: (0x204E4, "trampoline_att_write"),      # [0x0C194] event 0x200, other UUIDs -> write slots
    H_LOOP: (0x0D234, "trampoline_main_loop"),       # [0x1ADD0] main loop
    H_DISC: (0x1FC24, "trampoline_disconnect"),      # [0x0C0BC] event 4
    H_CCCD: (0x20420, "trampoline_cccd"),            # [0x0C09E] event 0x2000
    H_ACC_TICK: (0x05280, "trampoline_acc_tick"),
    **{h: (0x1F6DC, "trampoline_charger") for h in H_CHARGER},   # (SR16) charger detector calls
    H_TOUCH_A: (0x164D8, "trampoline_touch_read"),   # (SR16) touch poll: gpio_read(10)
    H_TOUCH_B: (0x164D8, "trampoline_touch_read"),   # (SR16) GPIO 10 IRQ callback: gpio_read(10)
    H_CONN_A: (0x1EA1C, "trampoline_conn_gate"),     # (SR16) event 0x8000: 187.5 ms request
    H_CONN_B: (0x1EA1C, "trampoline_conn_gate"),     # (SR16) 0x1000F200: 125/187.5 ms request    # [0x09668] accel timer callback
    H_ACC_TAP: (bytes.fromhex("5a48417a"), "trampoline_acc_tap"),  # [0x0847A] ldr r0,=0x200025E0; ldrb r1,[r0,#9]
    H_HX_WREG: (0x037A4, "trampoline_hx_wreg_gate"), # [0x1847E] HX write reg
    H_HX_RREG: (0x03756, "trampoline_hx_read_gate"), # [0x17B82] HX read reg
    H_HX_BURST: (0x03756, "trampoline_hx_read_gate"),  # [0x15B9C] HX burst read
    H_HX_TICK: (0x186D0, "trampoline_hx_tick_gate"), # [0x1C14C] -> PPG mode dispatcher
}
# Function pointers replaced (offset -> (original word, patch symbol)): the stock code calls them with blx
# NEVER a literal that the stock code also reuses: 0x095CC (0x5749, ROM RSSI getter) is ALSO loaded at
# 0x100095C2 and + 0xEE = ROM 0x5836, the connection setup -> hooking it made every connection fail
# (2026-12-09, ring locked out of BLE). A word hook needs every `ldr` of that literal checked first.
WORDS: dict[int, tuple[int, str]] = {}
# BLs replaced by NOPs (offset -> original target)
NOPS = {
    0x13F32: 0x117E4,   # [0x13452] Apple (ANCS/AMS) discovery start after connection
    0x0CD54: 0x1DB2E,   # [0x0D068] ANCS discovery
    0x0B9C8: 0x1DB2E,   # [0x0CE0C] AMS discovery
    0x1659A: 0x148A8,   # [0x154BE] HID report send (slot 4, removed)
}

# LibRing UUIDs (same as the SR08 firmware, custom_profile/user_custs1_def.h), little-endian
UUID_SVC = bytes.fromhex("ffeeddccbbaa99887766554433221100")
UUID_CTRL = bytes.fromhex("20ee8d0ce1f04a0cb325dc536a68862d")
UUID_ACC = bytes.fromhex("cc659fc1388b104ca28de54c659190f2")
UUID_BTN = bytes.fromhex("54cde5b5872e463fa81a4a153d558d36")
UUID_BATT = bytes.fromhex("8a673e35c00848708a0d0680c37551e1")
UUID_PPG = bytes.fromhex("2d565db0bfe02c91b644b6b81807dae7")


def alias(u128: bytes) -> int:
    """16-bit alias the PAR2860 uses for a 128-bit UUID (bytes 12..13, FUN_1001980C)."""
    return u128[12] | (u128[13] << 8)


def enc_bl(pc_off: int, target_off: int) -> bytes:
    disp = target_off - (pc_off + 4)
    if not (-(1 << 24) <= disp < (1 << 24)) or disp & 1:
        raise ValueError(f"BL out of range {pc_off:#x} -> {target_off:#x}")
    s = (disp >> 24) & 1
    j1 = (~(((disp >> 23) & 1) ^ s)) & 1
    j2 = (~(((disp >> 22) & 1) ^ s)) & 1
    hw1 = 0xF000 | (s << 10) | ((disp >> 12) & 0x3FF)
    hw2 = 0xD000 | (j1 << 13) | (1 << 12) | (j2 << 11) | ((disp >> 1) & 0x7FF)
    return struct.pack("<HH", hw1, hw2)


def dec_bl(img: bytes, pc_off: int) -> int | None:
    h1, h2 = struct.unpack_from("<HH", img, pc_off)
    if (h1 & 0xF800) != 0xF000 or (h2 & 0xD000) != 0xD000:
        return None
    s = (h1 >> 10) & 1
    i1 = ~(((h2 >> 13) & 1) ^ s) & 1
    i2 = ~(((h2 >> 11) & 1) ^ s) & 1
    imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
    if s:
        imm -= 1 << 25
    return pc_off + 4 + imm


# ---------------------------------------------------------------------------- GATT tables

def stock_values(stock: bytes) -> dict[int, bytes]:
    """Stock value records by handle (whole records, header included)."""
    base = GATT_START
    v = base + STOCK_DELTAS[0] - STOCK_DELTAS[1] + STOCK_DELTAS[2] + STOCK_DELTAS[3]
    out = {}
    while True:
        rl, h = struct.unpack_from("<HH", stock, v)
        if rl == 0xFFFF:
            break
        out[h] = stock[v : v + rl]
        v += rl
    return out


def stock_chars(stock: bytes) -> dict[int, bytes]:
    """Stock characteristic declaration records by value handle (16-bit UUIDs only)."""
    c = GATT_START + STOCK_DELTAS[0] - STOCK_DELTAS[1] + STOCK_DELTAS[2]
    out = {}
    while True:
        ln = stock[c]
        dh, _t, _p, vh = struct.unpack_from("<HHBH", stock, c + 1)
        if dh == 0xFFFF:
            break
        if ln == 10:
            out[vh] = stock[c : c + ln]
        c += ln
    return out


def build_gatt(stock: bytes) -> tuple[bytes, dict, dict[str, int]]:
    """5 tables, same formats as the stock ones (SY01/re/ble_gatt.md). Keeps GAP, GATT, the
    PixArt OTA service FF00 (handles 0x34-0x3B, the flasher uses 0x36/0x37), the RWFit service
    A00A (0x3C-0x41) and the 0x0BC0 vendor service (0x42-0x47); removes HID (0x0C-0x33: no
    pairing, no Apple/ANCS); adds LibRing at 0x48."""
    sv = stock_values(stock)

    # LibRing service: handle plan
    h = 0x48
    hdl = {"svc": h}
    chars = [("CTRL", UUID_CTRL, 0x0C, b"\x00" * 20, False),   # write, write w/o response
             ("ACC", UUID_ACC, 0x12, bytes([0, 0, 0, 0, 0, 0, 3, 127]), True),   # read, notify
             ("BTN", UUID_BTN, 0x12, b"\x00", True),
             ("BATT", UUID_BATT, 0x12, bytes([0, 0, 0, 2, 0, 123, 1, 3]), True),
             ("PPG", UUID_PPG, 0x1E, b"\x00" * 20, True)]                       # read, write, notify
    plan = []
    h += 1
    for name, u, props, val, notify in chars:
        decl, valh = h, h + 1
        cccd = h + 2 if notify else None
        h += 3 if notify else 2
        plan.append((name, u, props, val, decl, valh, cccd))
        hdl[name] = valh
        if cccd:
            hdl[name + "_CCCD"] = cccd

    # CCCD ("report") table: slot = notify index; 7 = FF01, 8 = B003, 9 = 0BC2 (stock code)
    rep = [
        (0x1801, 0x2A05, 0x000A, 0x000B),   # 0 Service Changed
        *[(0, 0, 0, 0)] * 6,                # 1-6 HID (removed; kept empty so 7/8/9 stay put)
        (0xFF00, 0xFF01, 0x0036, 0x0037),   # 7 PixArt OTA
        (0xA00A, 0xB003, 0x0040, 0x0041),   # 8 RWFit
        (0x0BC0, 0x0BC2, 0x0046, 0x0047),   # 9 vendor 0x0BC0
    ]
    slots = {}
    for name, u, props, val, decl, valh, cccd in plan:
        if cccd:
            slots[name] = len(rep)
            rep.append((alias(UUID_SVC), alias(u), valh, cccd))
    if len(rep) > 20:
        raise RuntimeError("CCCD table > 20 entries (the ROM clamps to 20)")
    rep_tbl = bytes([len(rep)]) + b"".join(struct.pack("<HHHHH", *e, 0) for e in rep)

    inc_tbl = bytes.fromhex("0affff0000ffffffff0000")
    if stock[GATT_START + STOCK_DELTAS[0] - STOCK_DELTAS[1] : GATT_START + STOCK_DELTAS[0]] != inc_tbl:
        raise RuntimeError("stock includes table differs")

    def svc16(s, e, u):
        return struct.pack("<BHHHH", 9, s, 0x2800, e, u)

    svc_tbl = (svc16(0x01, 0x07, 0x1800) + svc16(0x08, 0x0B, 0x1801) + svc16(0x34, 0x3B, 0xFF00)
               + svc16(0x3C, 0x41, 0xA00A) + svc16(0x42, 0x47, 0x0BC0)
               + struct.pack("<BHHH", 0x17, hdl["svc"], 0x2800, 0xFFFF) + UUID_SVC)

    def chr16(d, p, v, u):
        return struct.pack("<BHHBHH", 10, d, 0x2803, p, v, u)

    sc = stock_chars(stock)   # kept characteristics: copied from the stock table, unchanged
    chr_tbl = b"".join(sc[v] for v in (0x03, 0x05, 0x07, 0x0A, 0x36, 0x39, 0x3B, 0x3E, 0x40, 0x44, 0x46))
    exp = (chr16(0x02, 0x02, 0x03, 0x2A00) + chr16(0x04, 0x02, 0x05, 0x2A01) + chr16(0x06, 0x02, 0x07, 0x2A04)
           + chr16(0x09, 0x20, 0x0A, 0x2A05) + chr16(0x35, 0x1E, 0x36, 0xFF01) + chr16(0x38, 0x0E, 0x39, 0xFF02)
           + chr16(0x3A, 0x0E, 0x3B, 0xFF03) + chr16(0x3D, 0x1E, 0x3E, 0xB002) + chr16(0x3F, 0x12, 0x40, 0xB003)
           + chr16(0x43, 0x1C, 0x44, 0x0BC1) + chr16(0x45, 0x12, 0x46, 0x0BC2))
    if chr_tbl != exp:
        raise RuntimeError("stock characteristic table differs from the expected 2.5.5 one")
    for name, u, props, val, decl, valh, cccd in plan:
        chr_tbl += struct.pack("<BHHBH", 0x18, decl, 0x2803, props, valh) + u
    chr_tbl += struct.pack("<BHHBHH", 10, 0xFFFF, 0, 0, 0xFFFF, 0)

    def val16(h_, perm, u, val):
        return struct.pack("<HHBH", 7 + len(val), h_, perm, u) + val

    def val128(h_, perm, u, val):
        return struct.pack("<HHB", 21 + len(val), h_, perm) + u + val

    val_tbl = (val16(0x03, 0x10, 0x2A00, b"LibRing_SR16_000")   # max read length (RAM name)
               + val16(0x05, 0x10, 0x2A01, b"\x00\x00")         # appearance: none (was mouse)
               + b"".join(sv[k] for k in (0x07, 0x0A, 0x0B, 0x36, 0x37, 0x39, 0x3B, 0x3E, 0x40, 0x41, 0x44, 0x46, 0x47)))
    for name, u, props, val, decl, valh, cccd in plan:
        val_tbl += val128(valh, 0x90, u, val)
        if cccd:
            val_tbl += val16(cccd, 0x10, 0x2902, b"\x00\x00")
    val_tbl += b"\xff\xff\xff\xff"

    rep_off = GATT_START
    inc_off = rep_off + len(rep_tbl)
    svc_off = inc_off + len(inc_tbl)
    chr_off = svc_off + len(svc_tbl)
    val_off = chr_off + len(chr_tbl)
    end_off = val_off + len(val_tbl)
    deltas = {"svc": svc_off - rep_off, "chr": chr_off - inc_off, "val": val_off - chr_off}
    if not all(0 <= d <= 0xFF for d in deltas.values()):
        raise RuntimeError(f"GATT deltas out of imm8 range: {deltas}")
    if end_off > GATT_END:
        raise RuntimeError(f"GATT tables overflow: {end_off:#x} > {GATT_END:#x}")
    raw = rep_tbl + inc_tbl + svc_tbl + chr_tbl + val_tbl
    layout = {"rep": rep_off, "inc": inc_off, "svc": svc_off, "chr": chr_off, "val": val_off,
              "end": end_off, "deltas": deltas, "spare": GATT_END - end_off}

    defines = {
        "SLOT_LIBRING_ACC": slots["ACC"], "SLOT_LIBRING_BTN": slots["BTN"],
        "SLOT_LIBRING_BATT": slots["BATT"], "SLOT_LIBRING_PPG": slots["PPG"],
        "HDL_ACC_CCCD": hdl["ACC_CCCD"], "HDL_BTN_CCCD": hdl["BTN_CCCD"],
        "HDL_BATT_CCCD": hdl["BATT_CCCD"], "HDL_PPG_CCCD": hdl["PPG_CCCD"],
    }
    # the C code loops over SLOT_LIBRING_ACC..SLOT_LIBRING_PPG (clear_libring_cccds)
    if sorted(slots.values()) != list(range(slots["ACC"], slots["PPG"] + 1)):
        raise RuntimeError(f"LibRing CCCD slots not contiguous: {slots}")
    layout["handles"] = hdl
    layout["slots"] = slots
    return raw + b"\xff" * (GATT_END - end_off), layout, defines


# ---------------------------------------------------------------------------- compile + link

def find_clang() -> str:
    for c in (os.environ.get("CLANG"), shutil.which("clang"),
              str(Path.home() / "miniconda/envs/sy01-patch/bin/clang")):
        if c and Path(c).exists():
            return c
    raise RuntimeError("clang not found: conda env sy01-patch (README.md) or CLANG=/path/to/clang")


LAST_MAP: list[tuple[int, int, str, str]] = []   # last link: (address, size, symbol, section), for memmap.py


def compile_and_link(defines: dict[str, int], load_addr: int) -> tuple[bytes, dict[str, int], str]:
    clang = find_clang()
    ver = subprocess.run([clang, "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    with tempfile.TemporaryDirectory() as td:
        obj = Path(td) / "patch.o"
        cmd = [clang, "--target=thumbv6m-none-eabi", "-mcpu=cortex-m0", "-mthumb", "-Oz",
               "-ffreestanding", "-fno-builtin", "-fno-stack-protector", "-fno-jump-tables",
               "-fno-optimize-sibling-calls", "-fno-unwind-tables", "-fno-asynchronous-unwind-tables",
               "-Wall", "-Wextra", "-Werror",
               *[f"-D{k}={v}u" for k, v in defines.items()],
               *([f'-DAPP_MAIN="{APP_MAIN}"'] if APP_MAIN else []),
               f"-I{HERE.parent / 'app'}",
               "-c", str(SRC_PATH), "-o", str(obj)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode:
            raise RuntimeError(f"clang failed:\n{res.stderr}")
        elf = obj.read_bytes()

    if elf[:4] != b"\x7fELF" or elf[4] != 1 or elf[5] != 1:
        raise RuntimeError("not an ELF32 little-endian object")
    e_shoff = struct.unpack_from("<I", elf, 32)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", elf, 46)
    secs = []
    for i in range(e_shnum):
        sh = struct.unpack_from("<IIIIIIIIII", elf, e_shoff + i * e_shentsize)
        secs.append({"idx": i, "name_off": sh[0], "type": sh[1], "flags": sh[2], "offset": sh[4],
                     "size": sh[5], "link": sh[6], "info": sh[7], "align": max(1, sh[8]), "entsize": sh[9]})
    shstr = elf[secs[e_shstrndx]["offset"]:][: secs[e_shstrndx]["size"]]
    for s in secs:
        s["name"] = shstr[s["name_off"] : shstr.index(0, s["name_off"])].decode()

    alloc = [s for s in secs if (s["flags"] & 2) and s["size"] > 0]
    for s in alloc:
        if s["type"] == 8 or s["flags"] & 1:
            raise RuntimeError(f"writable/.bss section {s['name']}: all state must live at STATE_ADDR")

    def rank(n: str) -> int:
        return {".text.entry": 0, ".text.sec46": 1}.get(n, 2 if n.startswith(".rodata") else 3)

    alloc = [s for s in alloc if s["type"] == 1]   # PROGBITS only (drops .ARM.exidx)
    alloc.sort(key=lambda s: (rank(s["name"]), s["idx"]))
    blob = bytearray()
    vaddr: dict[int, int] = {}
    for s in alloc:
        while (load_addr + len(blob)) % max(4, s["align"]):
            blob.append(0)
        vaddr[s["idx"]] = load_addr + len(blob)
        blob += elf[s["offset"] : s["offset"] + s["size"]]
    while len(blob) % 4:
        blob.append(0)
    low_end = max((vaddr[s["idx"]] + s["size"] for s in alloc if rank(s["name"]) < 3), default=load_addr)

    symtab = next(s for s in secs if s["type"] == 2)
    strtab = elf[secs[symtab["link"]]["offset"]:][: secs[symtab["link"]]["size"]]
    syms = []
    for i in range(symtab["size"] // symtab["entsize"]):
        nm, val, size, info, other, shndx = struct.unpack_from("<IIIBBH", elf, symtab["offset"] + i * symtab["entsize"])
        syms.append({"name": strtab[nm : strtab.index(0, nm)].decode(), "value": val, "bind": info >> 4, "shndx": shndx,
                     "size": size})

    def sym_addr(i: int) -> int:
        sy = syms[i]
        if sy["shndx"] == 0:
            raise RuntimeError(f"undefined symbol {sy['name']} (libgcc/memcpy call?)")
        if sy["shndx"] == 0xFFF1:
            return sy["value"]
        return vaddr[sy["shndx"]] + sy["value"]

    for s in secs:
        if s["type"] != 9 or s["info"] not in vaddr:
            continue
        for i in range(s["size"] // s["entsize"]):
            r_off, r_info = struct.unpack_from("<II", elf, s["offset"] + i * s["entsize"])
            rtype, rsym = r_info & 0xFF, r_info >> 8
            P = vaddr[s["info"]] + r_off
            o = P - load_addr
            S = sym_addr(rsym)
            if rtype == 10:      # R_ARM_THM_CALL
                hw1, hw2 = struct.unpack_from("<HH", blob, o)
                sb = (hw1 >> 10) & 1
                i1 = ~(((hw2 >> 13) & 1) ^ sb) & 1
                i2 = ~(((hw2 >> 11) & 1) ^ sb) & 1
                add = (sb << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
                if sb:
                    add -= 1 << 25
                blob[o : o + 4] = enc_bl(P - BASE, (S & ~1) + add + 4 - BASE)
            elif rtype == 2:     # R_ARM_ABS32
                struct.pack_into("<I", blob, o, (S + struct.unpack_from("<I", blob, o)[0]) & 0xFFFFFFFF)
            elif rtype == 40:    # R_ARM_V4BX
                pass
            else:
                raise RuntimeError(f"unsupported relocation {rtype} ({syms[rsym]['name']})")

    exported = {sy["name"]: vaddr[sy["shndx"]] + (sy["value"] & ~1)
                for sy in syms if sy["name"] and sy["shndx"] in vaddr and sy["bind"] == 1}
    exported["__low_end"] = low_end              # end of .text.entry + .text.sec46 + .rodata
    names = {s["idx"]: s["name"] for s in alloc}
    LAST_MAP[:] = sorted((vaddr[sy["shndx"]] + (sy["value"] & ~1), sy["size"], sy["name"], names[sy["shndx"]])
                         for sy in syms if sy["name"] and sy["shndx"] in vaddr and sy["size"])
    return bytes(blob), exported, ver


# ---------------------------------------------------------------------------- patch

def git_version() -> tuple[int, int, str]:
    """(4-byte commit prefix, flags bit 0 = uncommitted changes in patch/, text)."""
    try:
        h = subprocess.run(["git", "-C", str(HERE), "rev-parse", "HEAD"], capture_output=True,
                           text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(HERE), "status", "--porcelain", "--", "."],
                               capture_output=True, text=True, check=True).stdout.strip()
        return int(h[:8], 16), (1 if dirty else 0), h[:7] + ("+" if dirty else "")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return 0, 0x02, "unknown"


SKIP_HOOKS: set[int] = set()   # debug variants (--skip-hook): hook sites left stock
EXTRA_DEFINES: dict[str, int] = {}   # debug variants: extra -D flags
APP_MAIN = ""                        # stage 4: app source (default ../app/main.c), build.py --app FILE


def hooks_for(stage: int) -> dict:
    return {o: v for o, v in HOOKS.items()
            if (stage >= 3 or o in STAGE_HOOKS[stage]) and o not in SKIP_HOOKS
            and (o != H_DISPLAY or stage >= 4)}


def build(stock: bytes, stage: int = 3) -> tuple[bytes, dict, dict[str, int]]:
    if len(stock) != STOCK_SIZE or not hashlib.sha256(stock).hexdigest().startswith(STOCK_SHA256):
        raise RuntimeError("not the stock SR16 2.5.5 image (size/sha256)")
    gatt, layout, defines = build_gatt(stock)
    ver, flags, ver_text = git_version()
    defines |= {"PATCH_VERSION": ver, "PATCH_FLAGS": flags, "PATCH_STAGE": stage} | EXTRA_DEFINES
    blob, syms, clang_ver = compile_and_link(defines, BASE + PATCH_OFF)
    if PATCH_OFF + len(blob) > MAX_IMAGE_END:
        raise RuntimeError(f"image too big: {PATCH_OFF + len(blob):#x} > {MAX_IMAGE_END:#x}")
    low_end = syms.pop("__low_end") - BASE
    if low_end > SEC46_END:
        raise RuntimeError(f"always-on code/rodata ends at {low_end:#x} > {SEC46_END:#x} (sector 46)")

    img = bytearray(stock + blob)
    for off, (orig, sym) in hooks_for(stage).items():
        exp = orig if isinstance(orig, bytes) else enc_bl(off, orig)
        if img[off : off + 4] != exp:
            raise RuntimeError(f"hook {sym} @ {off:#x}: {img[off:off+4].hex()} != {exp.hex()}")
        img[off : off + 4] = enc_bl(off, syms[sym] - BASE)
    for off, (orig, sym) in WORDS.items():
        if struct.unpack_from("<I", img, off)[0] != orig:
            raise RuntimeError(f"word {sym} @ {off:#x}: {img[off:off+4].hex()} != {orig:#010x}")
        struct.pack_into("<I", img, off, syms[sym] | 1)
    for off, orig in NOPS.items():
        if img[off : off + 4] != enc_bl(off, orig):
            raise RuntimeError(f"NOP site {off:#x}: unexpected bytes {img[off:off+4].hex()}")
        img[off : off + 4] = b"\x00\xbf\x00\xbf"
    for off, b in IMM_ORIG.items():
        if img[off : off + 2] != b:
            raise RuntimeError(f"GATT immediate @ {off:#x}: {img[off:off+2].hex()} != {b.hex()}")
    if struct.unpack_from("<I", img, GATT_BASE_LITERAL)[0] != BASE + GATT_START:
        raise RuntimeError("GATT base literal moved")
    img[GATT_START:GATT_END] = gatt
    img[IMM_SVC] = layout["deltas"]["svc"]
    img[IMM_CHR] = layout["deltas"]["chr"]
    img[IMM_VAL] = layout["deltas"]["val"]

    img = bytes(img)
    meta = {
        "stage": stage,
        "stock_sha256": hashlib.sha256(stock).hexdigest(),
        "clang": clang_ver,
        "version": ver_text,
        "patch_size": len(blob),
        "image_size": len(img),
        "image_end": hex(len(img)),
        "always_on_end": hex(low_end),
        "headroom_to_0x2F000": SEC46_END - low_end,
        "headroom_to_0x30000": MAX_IMAGE_END - len(img),
        "sum16": f"0x{sum(img) & 0xFFFF:04x}",
        "sha256": hashlib.sha256(img).hexdigest(),
        "gatt": {k: (hex(v) if isinstance(v, int) else v) for k, v in layout.items()},
        "defines": defines,
        "symbols": {k: hex(v) for k, v in sorted(syms.items())},
    }
    return img, meta, syms


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stage", type=int, choices=(1, 2, 3, 4), default=3,
                    help="1: LibRing service + name + battery + diagnostics, 2: + accelerometer, 3: + PPG, 4: + app (app/main.c)")
    ap.add_argument("--no-verify", action="store_true", help="skip verify.py (never for flashing)")
    ap.add_argument("--skip-hook", action="append", default=[], choices=("adv",),
                    help="debug variant: leave this hook site stock (adv: stock name/advertising)")
    ap.add_argument("--adv-passthru", action="store_true",
                    help="debug variant: stock advertising data through the hook, only counted")
    ap.add_argument("--no-ram-name", action="store_true",
                    help="debug variant: the advertising hook leaves the stock RAM name alone")
    ap.add_argument("--app", help="stage 4: app source file instead of app/main.c (e.g. app/examples/fluid.c)")
    a = ap.parse_args()
    if a.app:
        globals()["APP_MAIN"] = str(Path(a.app).resolve())
    SKIP_HOOKS.update({"adv": H_ADV}[k] for k in a.skip_hook)
    if a.no_ram_name:
        EXTRA_DEFINES["PATCH_RAM_NAME"] = 0
    if a.adv_passthru:
        EXTRA_DEFINES["PATCH_ADV_PASSTHRU"] = 1
    if __name__ == "__main__":   # verify.py imports "build": same set there
        sys.path.insert(0, str(HERE))
        import build as _self
        _self.SKIP_HOOKS.update(SKIP_HOOKS)
        _self.EXTRA_DEFINES.update(EXTRA_DEFINES)
        _self.APP_MAIN = APP_MAIN
    stock = STOCK_PATH.read_bytes()
    img, meta, syms = build(stock, a.stage)
    meta["skip_hooks"] = a.skip_hook
    print(f"stage {a.stage}: built {meta['image_size']} B (patch {meta['patch_size']} B, ends {meta['image_end']}, "
          f"{meta['headroom_to_0x30000']} B below 0x30000; always-on part ends {meta['always_on_end']}, "
          f"{meta['headroom_to_0x2F000']} B below 0x2F000), GATT spare {int(meta['gatt']['spare'], 16)} B, "
          f"version {meta['version']}, sum16 {meta['sum16']}")
    report = {"build": meta}
    if not a.no_verify:
        import verify  # noqa: E402  (needs unicorn + capstone)
        print("verifying in the emulator (Unicorn, ~1 min):", flush=True)
        res = verify.verify(stock, img, syms, meta)
        report["verify"] = res
        for name, r in res["gates"].items():
            if r["status"] != "PASS":
                print(f"  [{r['status']}] {name}: {r.get('detail')}")
        if res["all_pass"]:
            print(f"  all {len(res['gates'])} gates PASS")
        if not res["all_pass"]:
            print("VERIFICATION FAILED: nothing written", file=sys.stderr)
            return 1
    OUT_DIR.mkdir(exist_ok=True)
    var = "".join(f"_no{k}" for k in a.skip_hook) + ("_noramname" if a.no_ram_name else "") + ("_advpass" if a.adv_passthru else "")
    out = OUT_DIR / f"{OUT_NAME}_s{a.stage}{var}{'' if not a.no_verify else '_UNVERIFIED'}.bin"
    out.write_bytes(img)
    out.with_suffix(".json").write_text(json.dumps(report, indent=1) + "\n")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
