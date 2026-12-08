#!/usr/bin/env python3
"""extra.py -- map the 2.1.4-only items of SY01/patch/build.py to 2.5.9 and SR16 2.5.5."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fwmatch import Image, IMG, map_code, BASE
im = {k: Image(p) for k, p in IMG.items()}
ITEMS = [  # (name, kind, 2.1.4 offset)
    ("STOCK_CONN_PARAM", "func", 0x1D31C),
    ("NOP ancs_ams_start", "site", 0x13452), ("NOP ancs_disc", "site", 0x0D068),
    ("NOP ams_disc", "site", 0x0CE0C), ("NOP hid_report", "site", 0x154BE),
    ("GATT_PARSE FUN_10013538", "func", 0x13538), ("GATT_BASE_LITERAL ldr site", "site", 0x13540),
]
for name, kind, o in ITEMS:
    row = [f"{name:28s} 2.1.4 0x{BASE+o:08X}"]
    for k in ("259", "255"):
        pos, sc, s2 = map_code(im["214"], im[k], o, kind)
        extra = ""
        if kind == "site":
            t = im[k].bl_target(pos)
            extra = f" BL->0x{BASE+t:08X}" if t is not None else " (not BL)"
        row.append(f"{k}: 0x{BASE+pos:08X} {sc:.2f}/{s2:.2f}{extra}")
    print("  ".join(row))
