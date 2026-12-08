#!/usr/bin/env python3
"""thumbdis.py IMAGE ADDR [COUNT]  -- Thumb disassembly of a PixArt image loaded at 0x10000000."""
import sys
from pathlib import Path
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
BASE = 0x10000000
img = Path(sys.argv[1]).read_bytes()
a = int(sys.argv[2], 16) & ~1
n = int(sys.argv[3]) if len(sys.argv) > 3 else 24
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
off = a - BASE
for i, ins in enumerate(md.disasm(img[off:off + 4 * n], a)):
    if i >= n:
        break
    print(f"{ins.address:08X}  {ins.bytes.hex():10s} {ins.mnemonic} {ins.op_str}")
