#!/usr/bin/env python3
"""callers.py REF_IMAGE TGT_IMAGE REF_FUNC  -- map a function REF -> TGT and list its BL callers in both."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from fwmatch import Image, map_code, BASE
ref, tgt = Image(sys.argv[1]), Image(sys.argv[2])
f = int(sys.argv[3], 16) - BASE
pos, sc, s2 = map_code(ref, tgt, f, "func")
print(f"func 0x{BASE+f:08X} -> 0x{BASE+pos:08X} ({sc:.2f}/{s2:.2f})")
for name, im, fo in (("ref", ref, f), ("tgt", tgt, pos)):
    cs = [BASE + int(i) * 2 for i in np.nonzero(im.isbl)[0] if im.bl_target(int(i) * 2) == fo]
    print(name, "callers:", " ".join(f"0x{c:08X}" for c in cs))
