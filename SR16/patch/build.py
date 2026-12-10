#!/usr/bin/env python3
"""Build the LibRing patch for the SR16 stock firmware 30380000 2.5.5 (SY14V10).

Port of SY01/patch (2.1.4), itself a port of the 2.5.9 "patch03b" from
@yuxiangcheng2002's private repo: every address re-resolved for SR16 2.5.5
(../re/address_map.md, ../tools/fwmatch.py). The GATT table is the 2.5.9 one: the 0x0BC0
vendor service (handles 0x42-0x47, CCCD slot 9) is kept, LibRing starts at 0x48.

    python3 build.py --stage 4  # build + offline verification (verify.py), then write build/
    python3 build.py --no-verify

This file is the SR16 configuration (stock image, hook sites, GATT layout); the builder is
../../shared/pixart/patch/patchlib.py, the C code sr16_patch255.c + ../../shared/pixart/patch/core.c.
Needs clang with the ARM target (conda env "sy01-patch", see README.md) or CLANG=...
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
STOCK_PATH = HERE.parent / "stock_fw" / "SR16_30380000_V2.5.5.bin"
STOCK_SHA256 = "08debc19"  # prefix checked below; full digest printed in the report
STOCK_SIZE = 0x2DAD8
SRC_PATH = HERE / "sr16_patch255.c"           # + ../../shared/pixart/patch/core.c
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

NAME = "SR16 2.5.5"
MAX_STAGE = 4
STAGE4_HOOKS = (H_DISPLAY,)

# GATT layout (patchlib.build_gatt): kept stock parts, LibRing after them
LIB_START = 0x48                                        # first LibRing handle
REP_KEPT = [(0xFF00, 0xFF01, 0x0036, 0x0037),           # CCCD slot 7 PixArt OTA
            (0xA00A, 0xB003, 0x0040, 0x0041),           # 8 RWFit
            (0x0BC0, 0x0BC2, 0x0046, 0x0047)]           # 9 vendor 0x0BC0
SVC_KEPT = [(0x01, 0x07, 0x1800), (0x08, 0x0B, 0x1801), (0x34, 0x3B, 0xFF00), (0x3C, 0x41, 0xA00A),
            (0x42, 0x47, 0x0BC0)]
CHR_KEPT = [(0x02, 0x02, 0x03, 0x2A00), (0x04, 0x02, 0x05, 0x2A01), (0x06, 0x02, 0x07, 0x2A04),
            (0x09, 0x20, 0x0A, 0x2A05), (0x35, 0x1E, 0x36, 0xFF01), (0x38, 0x0E, 0x39, 0xFF02),
            (0x3A, 0x0E, 0x3B, 0xFF03), (0x3D, 0x1E, 0x3E, 0xB002), (0x3F, 0x12, 0x40, 0xB003),
            (0x43, 0x1C, 0x44, 0x0BC1), (0x45, 0x12, 0x46, 0x0BC2)]   # (decl, props, value handle, uuid)
VAL_KEPT = (0x07, 0x0A, 0x0B, 0x36, 0x37, 0x39, 0x3B, 0x3E, 0x40, 0x41, 0x44, 0x46, 0x47)
RAM_NAME = b"LibRing_SR16_000"                          # GAP name value: its max read length
DOC = __doc__

sys.path.insert(0, str(HERE.parent.parent / "shared" / "pixart" / "patch"))
import patchlib  # noqa: E402

patchlib.setup(globals())
from patchlib import *  # noqa: E402,F401,F403  (build, hooks_for, enc_bl, ... for verify.py / tools)

if __name__ == "__main__":
    raise SystemExit(patchlib.main())
