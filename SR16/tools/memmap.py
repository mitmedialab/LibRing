#!/usr/bin/env python3
"""memmap.py -- what fills the SR16 firmware image (one OTA bank), as ASCII bars.

  python3 memmap.py            # stage 4 (app), current app/main.c + anim.h
  python3 memmap.py --stage 3

Builds the image like patch/build.py (no emulator checks) and groups the patch symbols.
The ring holds ONE image per bank (no files): the stock 2.5.5 firmware, our patch after it, and
free space up to the limits below. anim.h is rewritten by each `make GIF=...`: one animation only.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "patch"))
import build as B  # noqa: E402

GROUPS = [  # (label, test on symbol name)
    ("animation (anim.h)", lambda n: n.startswith("anim_")),
    ("font 5x7", lambda n: n.startswith("font5x7")),
    ("app (main.c or --app)", lambda n: n in ("app_setup", "app_loop", "splat", "clamp")),
    ("app runtime (lr_*, scan)", lambda n: n.startswith(("lr_", "app_", "patch_display", "__aeabi", "put_col",
                                                         "APP_ONTIME"))),
    ("PPG (HX3918)", lambda n: "ppg" in n or "hx" in n or n.startswith(("sensor_", "exec_", "flush_urgent",
                                                                        "compute_rate"))),
    ("BLE: diagnostics, battery", lambda n: n.startswith(("diag_", "read_batt", "read_rep", "read_bytes"))),
    ("accelerometer", lambda n: "acc" in n),
    ("main loop (button, queue)", lambda n: n == "patch_main_step"),
    ("BLE: GATT read/write", lambda n: n.startswith("patch_att")),
    ("BLE: name/advertising", lambda n: n.startswith("patch_adv")),
    ("boot/disconnect/CCCD/gates", lambda n: n.startswith(("patch_", "ensure_init", "mem_zero", "process_"))),
    ("hook trampolines", lambda n: n.startswith("trampoline_")),
]


def bar(label, size, scale, width=46, mark="*"):
    n = max(1, round(size / scale)) if size else 0
    kb = f"{size / 1024:6.1f} KB" if size >= 1024 else f"{size:6d} B "
    return f"  {kb} : {label:<28} {mark * min(n, width)}{'>' if n > width else ''}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stage", type=int, default=4, choices=(1, 2, 3, 4))
    ap.add_argument("--app", help="app source (default app/main.c)")
    a = ap.parse_args()
    if a.app:
        B.patchlib.APP_MAIN = os.path.abspath(a.app)   # the builder reads it (shared/pixart/patch/patchlib.py)
    img, meta, syms = B.build(B.STOCK_PATH.read_bytes(), a.stage)
    stock = B.PATCH_OFF
    patch = len(img) - stock
    # group the patch symbols (unnamed bytes: inlined helpers, alignment, literal pools)
    got = {g: 0 for g, _ in GROUPS}
    seen = 0
    for addr, size, name, _sec in B.LAST_MAP:
        g = next((g for g, t in GROUPS if t(name)), None)
        if g is None:
            continue
        got[g] += size
        seen += size
    other = patch - seen

    print(f"SR16 image, stage {a.stage} (one OTA bank = 0x31000 = {0x31000 // 1024} KB)\n")
    scale = 0x31000 / 46
    print(bar("stock firmware 2.5.5", stock, scale, mark="#"))
    print(bar("LibRing patch", patch, scale))
    print(bar("free to 0x30000 (our limit)", B.MAX_IMAGE_END - len(img), scale, mark="."))
    print(bar("sector 48 (kept free)", 0x31000 - B.MAX_IMAGE_END, scale, mark="-"))

    print(f"\nLibRing patch ({patch} B), zoom:\n")
    rows = sorted(((s, g) for g, s in got.items() if s), reverse=True) + [(other, "other (inlined, padding)")]
    scale = max(s for s, _ in rows) / 40
    for s, g in rows:
        print(bar(g, s, scale))
    print(bar("free to 0x30000", B.MAX_IMAGE_END - len(img), scale, mark="."))

    lo = int(meta["always_on_end"], 16)
    print(f"\nLimits: always-on code below 0x2F000: {0x2F000 - lo} B free;"
          f" whole image below 0x30000: {B.MAX_IMAGE_END - len(img)} B free.")
    print("The biggest anim_* / font / functions:")
    for addr, size, name, sec in sorted(B.LAST_MAP, key=lambda t: -t[1])[:8]:
        print(f"  {size:6d} B  {name:<28} {sec}  @0x{addr - B.BASE:05X}")


if __name__ == "__main__":
    main()
