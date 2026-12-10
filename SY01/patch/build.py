#!/usr/bin/env python3
"""Build the LibRing patch for the SY01 stock firmware 30330000 2.1.4 (PR07V21).

Port of the 2.5.9 "patch03b" from @yuxiangcheng2002's private repo
(ble-re/rwfit/build_sy01_patch03b.py): every address re-resolved for 2.1.4.
2.1.4 has no 0x0BC0 vendor service: LibRing starts at 0x42.

    python3 build.py --stage 3  # build + offline verification (verify.py), then write build/
    python3 build.py --no-verify

This file is the SY01 configuration (stock image, hook sites, GATT layout); the builder is
../../shared/pixart/patch/patchlib.py, the C code sy01_patch214.c + ../../shared/pixart/patch/core.c.
Needs clang with the ARM target (conda env "sy01-patch", see README.md) or CLANG=...
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
STOCK_PATH = HERE.parent / "stock_fw" / "PR07V21_SY01_30330000_V2.1.4_HBAT_20250807.bin"
STOCK_SHA256 = "8fb5ee37"  # prefix checked below; full digest printed in the report
STOCK_SIZE = 0x2AB68
SRC_PATH = HERE / "sy01_patch214.c"           # + ../../shared/pixart/patch/core.c
OUT_DIR = HERE / "build"
OUT_NAME = "sy01_libring_214"

BASE = 0x10000000
PATCH_OFF = STOCK_SIZE        # the patch is appended to the image
MAX_IMAGE_END = 0x2F000       # the 2.5.9 image (0x2E3AC) is known to fit a bank; stride 0x31000
SEC46_END = MAX_IMAGE_END     # the whole patch sits below 0x2F000: no sector 47 split here
STATE_ADDR = 0x20007DC0       # 256 B scratch above the stack (probed free on 2.5.9, same ROM)
STATE_SIZE = 0x100

# GATT tables: stock region (CCCD table .. value terminator), see re/ble_gatt.md
GATT_START = 0x2944C
GATT_END = 0x2987B
GATT_BASE_LITERAL = 0x135F0   # literal 0x1002944C loaded by FUN_10013538
IMM_SVC = 0x13544             # adds r0,#0x66   (services = base + imm)
IMM_INC = 0x13548             # subs r0,#0x0B   (includes = services - 11, unchanged)
IMM_CHR = 0x1354C             # adds r0,#0x38   (chars = includes + imm)
IMM_VAL = 0x13550             # adds r0,#0xE6   (values = chars + imm)
IMM_ORIG = {IMM_SVC: b"\x66\x30", IMM_INC: b"\x0b\x38", IMM_CHR: b"\x38\x30", IMM_VAL: b"\xe6\x30"}
STOCK_DELTAS = (0x66, 0x0B, 0x38, 0xE6)

# Hook sites: offset -> (original BL target offset, or raw bytes; trampoline symbol)
H_BOOT, H_ADV, H_READ, H_WRITE, H_LOOP, H_DISC, H_CCCD = 0x1AD32, 0x0BEAE, 0x0C138, 0x0C194, 0x1ADD0, 0x0C0BC, 0x0C09E
H_ACC_TICK, H_ACC_TAP, H_HX_WREG, H_HX_RREG, H_HX_BURST, H_HX_TICK = 0x09668, 0x0847A, 0x1847E, 0x17B82, 0x15B9C, 0x1C14C
# Stage (one feature at a time): which hooks each stage installs
STAGE_HOOKS = {
    1: (H_BOOT, H_ADV, H_READ, H_WRITE, H_DISC, H_CCCD),
    2: (H_BOOT, H_ADV, H_READ, H_WRITE, H_DISC, H_CCCD, H_LOOP, H_ACC_TICK, H_ACC_TAP),
}
HOOKS = {
    H_BOOT: (0x1C660, "trampoline_boot"),            # main(): before advertising starts
    H_ADV: (0x1D110, "trampoline_adv_set"),          # FUN_1000BE10: set adv + scan rsp
    H_READ: (0x0BD54, "trampoline_att_read"),        # event 0x100 -> read handler
    H_WRITE: (0x1E96C, "trampoline_att_write"),      # event 0x200, other UUIDs -> write slots
    H_LOOP: (0x0D4D8, "trampoline_main_loop"),       # main loop
    H_DISC: (0x1E128, "trampoline_disconnect"),      # event 4
    H_CCCD: (0x1E8A8, "trampoline_cccd"),            # event 0x2000
    H_ACC_TICK: (0x07F74, "trampoline_acc_tick"),    # accel timer callback FUN_10009664
    H_ACC_TAP: (bytes.fromhex("5a48417a"), "trampoline_acc_tap"),  # ldr r0,=0x200025B4; ldrb r1,[r0,#9]
    H_HX_WREG: (0x06254, "trampoline_hx_wreg_gate"), # FUN_10018474 HX write reg
    H_HX_RREG: (0x06206, "trampoline_hx_read_gate"), # FUN_10017B72 HX read reg
    H_HX_BURST: (0x06206, "trampoline_hx_read_gate"),  # FUN_10015B94 HX burst read
    H_HX_TICK: (0x17560, "trampoline_hx_tick_gate"), # FUN_1001C144 -> PPG mode dispatcher
}
# BLs replaced by NOPs (offset -> original target)
NOPS = {
    0x13452: 0x11414,   # Apple (ANCS/AMS) discovery start after connection
    0x0D068: 0x1C6DA,   # ANCS discovery
    0x0CE0C: 0x1C6DA,   # AMS discovery
    0x154BE: 0x13C1C,   # HID report send (slot 4, removed)
}

NAME = "SY01 2.1.4"
MAX_STAGE = 3

# GATT layout (patchlib.build_gatt): kept stock parts, LibRing after them
LIB_START = 0x42                                        # first LibRing handle
REP_KEPT = [(0xFF00, 0xFF01, 0x0036, 0x0037),           # CCCD slot 7 PixArt OTA
            (0xA00A, 0xB003, 0x0040, 0x0041)]           # 8 RWFit
SVC_KEPT = [(0x01, 0x07, 0x1800), (0x08, 0x0B, 0x1801), (0x34, 0x3B, 0xFF00), (0x3C, 0x41, 0xA00A)]
CHR_KEPT = [(0x02, 0x02, 0x03, 0x2A00), (0x04, 0x02, 0x05, 0x2A01), (0x06, 0x02, 0x07, 0x2A04),
            (0x09, 0x20, 0x0A, 0x2A05), (0x35, 0x1E, 0x36, 0xFF01), (0x38, 0x0E, 0x39, 0xFF02),
            (0x3A, 0x0E, 0x3B, 0xFF03), (0x3D, 0x0C, 0x3E, 0xB002), (0x3F, 0x12, 0x40, 0xB003)]
VAL_KEPT = (0x07, 0x0A, 0x0B, 0x36, 0x37, 0x39, 0x3B, 0x3E, 0x40, 0x41)
RAM_NAME = b"LibRing_SY01_000"                          # GAP name value: its max read length
DOC = __doc__

sys.path.insert(0, str(HERE.parent.parent / "shared" / "pixart" / "patch"))
import patchlib  # noqa: E402

patchlib.setup(globals())
from patchlib import *  # noqa: E402,F401,F403  (build, hooks_for, enc_bl, ... for verify.py / tools)

if __name__ == "__main__":
    raise SystemExit(patchlib.main())
