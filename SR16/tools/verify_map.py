#!/usr/bin/env python3
"""Map the extra 2.1.4 addresses SY01/patch/verify.py uses into SR16 2.5.5.

Two routes, cross-checked: 2.1.4 -> 2.5.5 directly, and 2.1.4 -> 2.5.9 -> 2.5.5.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fwmatch import Image, IMG, map_code, map_data, BASE

FUNCS = {   # verify.py name: 2.1.4 address
    "MAIN": 0x1001AD08, "EVENT_CB": 0x1000C068, "GATT_REG": 0x1001D3AC, "ADV_START": 0x10013328,
    "ADV_PARAMS": 0x1001D120, "ADV_ENABLE": 0x1001D1CC, "ACC_FIFO_READER": 0x100081D8,
    "ACC_I2C_READ": 0x10007D4C, "ACC_I2C_X": 0x10007D7C, "OTA_RX": 0x1001B26C, "OTA_FF03": 0x1001B514,
    "OTA_STAT1": 0x1001B508, "OTA_STAT2": 0x1001B564, "GATT_PARSE": 0x10013538,
}
SITES = {"GATT_PARSE_AFTER_REG": 0x1001355A}
DATA = {"APP_CB_PTR": 0x20002030}

r214, r259, t = Image(IMG["214"]), Image(IMG["259"]), Image(IMG["255"])
for name, a in {**FUNCS, **SITES}.items():
    kind = "func" if name in FUNCS else "site"
    o = a - BASE
    d, sd, s2d = map_code(r214, t, o, kind)
    m, sm, _ = map_code(r214, r259, o, kind)
    v, sv, s2v = map_code(r259, t, m, kind)
    ok = "AGREE" if d == v else "DIFFER"
    print(f"{name:22s} {a:#x} -> direct {BASE+d:#x} ({sd:.2f}/{s2d:.2f})  via 2.5.9 {BASE+m:#x} ({sm:.2f}) "
          f"-> {BASE+v:#x} ({sv:.2f}/{s2v:.2f})  {ok}")
for name, a in DATA.items():
    print(name, hex(a), "direct", {hex(k): c for k, c in map_data(r214, t, a).most_common(3)})
    v1 = map_data(r214, r259, a).most_common(1)
    if v1:
        a9 = v1[0][0]
        print("   via 2.5.9", hex(a9), {hex(k): c for k, c in map_data(r259, t, a9).most_common(3)})
