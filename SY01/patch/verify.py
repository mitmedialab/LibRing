#!/usr/bin/env python3
"""Offline verification of the SY01 2.1.4 LibRing patch (called by build.py).

The gates are in ../../shared/pixart/patch/emu.py (shared with the SR16); this file sets the SY01 2.1.4
stock addresses. Ported from sy01_verify*.py (2.5.9) of @yuxiangcheng2002's private repo,
rewritten for the 2.1.4 addresses.

    python3 verify.py [--stage=N] [--no-mutations] [-v]
"""
from __future__ import annotations

import sys
from pathlib import Path

import build as B

MAIN = 0x1001AD08
# 2.1.4 RAM (sy01_patch214.c)
BLE_CONN, SR_LEN, REP_TBL_PTR = 0x20002025, 0x2000202A, 0x2000202C
CONN_RETRY = 50                     # CONN_RETRY_DROPS in the patch
SR_MAX = 31                         # scan response buffer
BATT_PCT, BATT_MV, BATT_CHG = 0x200021C5, 0x200021C6, 0x2000229E
ACC_STATE, ACC_CTX = 0x200023F0, 0x200025B4
ACC_IDLE = 0x0A              # ACC_STATE idle counter field
HX_ID, HX_MODE_CACHE, PXI_CFG, DEV_NAME = 0x2000246B, 0x20002483, 0x20002518, 0x20004938
ACC_TIMER = 0x20004844       # *(0x10029C4C)
APP_CB_PTR = 0x20002030      # app callback the event handler calls
# 2.1.4 stock functions
F_EVENT = 0x1000C068         # app event callback
F_GATT_REG = 0x1001D3AC
F_GATT_PARSE, F_GATT_PARSE_STOP = 0x10013538, 0x1001355A
F_ADV_START, F_ADV_PARAMS, F_ADV_ENABLE = 0x10013328, 0x1001D120, 0x1001D1CC
F_ACC_FIFO = 0x100081D8      # SC7A20 FIFO reader (x, y, z columns)
F_ACC_I2C_RD, F_ACC_I2C_WR = 0x10007D4C, 0x10007D7C
F_OTA_RX, F_OTA_FF03, F_OTA_ST1, F_OTA_ST2 = 0x1001B26C, 0x1001B514, 0x1001B508, 0x1001B564
S_BOOT_CALLEE, S_LOOP_CALLEE, S_DISC_CALLEE, S_CCCD_CALLEE = 0x1001C660, 0x1000D4D8, 0x1001E128, 0x1001E8A8
S_ACC_TICK_CALLEE, S_HX_TICK_CALLEE = 0x10007F74, 0x10017560
S_GET_ADDR, S_SET_ADV, S_READ_RSP, S_ATT_READ, S_ATT_WRITE = 0x1001D220, 0x1001D110, 0x1001D5B4, 0x1000BD54, 0x1001E96C
S_GET_MTU, S_NOTIFY, S_ACC_MODE = 0x10019F18, 0x100135F8, 0x10005F48
S_T_CREATE, S_T_START, S_T_STOP = 0x10010E9C, 0x10010F2C, 0x10010FC8
S_HX_W, S_HX_R, S_HX_INIT, S_HX_MODE, S_DELAY, S_CONN = 0x10006254, 0x10006206, 0x1001569A, 0x10017354, 0x1001CD9C, 0x1001D31C
LIB = 0x42                   # first LibRing handle (2.1.4 has no 0x0BC0 vendor service)
# test buffers: RAM above the app's stack top (0x20007688) and below the patch state
S_REP = 0x20007700           # CCCD table copy (ROM RAM in the real ring)
S_MSG = 0x20007800           # event messages
S_DATA = 0x20007880          # write data
S_COLS = 0x20007900          # accel X/Y/Z columns (3 x 64 B)
S_LAYOUT = 0x20007A00        # flash layout descriptor
S_SP = 0x20007680            # initial SP is 0x20007688
ADDR7 = bytes([0x00, 0xF3, 0x20, 0x00, 0x00, 0x33, 0x30])   # 30:33:00:00:20:F3 (Cedric's ring)
NAME = b"LibRing_SY01_0F3"
PING = b"S4"                        # diagnostics ping reply
ACC_TICKS = 6554                    # ACC_TICKS_FAST in the patch (200 ms)
SR_UUID128 = True

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "shared" / "pixart" / "patch"))
import emu  # noqa: E402

emu.setup(globals())
from emu import *  # noqa: E402,F401,F403  (emulator + helpers)

verify = emu.verify

if __name__ == "__main__":
    emu.cli()
