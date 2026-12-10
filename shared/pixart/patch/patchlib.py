#!/usr/bin/env python3
"""LibRing patch builder, shared by the PixArt PAR2860 rings (SR16, SY01).

Each ring's patch/build.py sets the ring's configuration (stock image, hook sites, GATT layout),
calls setup(globals()) and main(). Steps:
  1. Check the stock image (sha256).
  2. Build the 5 GATT tables (LibRing service, HID removed) in place of the stock ones,
     and the C defines (handles, CCCD slots, 16-bit UUID aliases).
  3. Compile the ring's patch file (clang, Thumb-1, -Oz; it includes core.c), link it at the end
     of the image, check the original bytes of every hook site, write the BLs and the NOPs.
  4. verify.py (Unicorn, the ring's checks + emu.py): static diff, GATT parse, boot/advertising,
     hook ABI, streams, OTA path.
  5. Only if everything passes: write build/<OUT_NAME>_s<stage>.bin (+ .json report).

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

PIXART = Path(__file__).resolve().parent   # shared/pixart/patch

# Ring configuration (setup() copies the ring build.py's upper-case names here):
#   NAME, HERE (ring patch/), STOCK_PATH, STOCK_SHA256, STOCK_SIZE, SRC_PATH, OUT_DIR, OUT_NAME,
#   BASE, PATCH_OFF, SEC46_END, MAX_IMAGE_END, MAX_STAGE, STATE_ADDR/SIZE, APP_ADDR/SIZE,
#   GATT_START/END, GATT_BASE_LITERAL, IMM_*, STOCK_DELTAS, H_* hook sites, STAGE_HOOKS,
#   STAGE4_HOOKS, HOOKS, WORDS, NOPS, LIB_START, REP_KEPT, SVC_KEPT, CHR_KEPT, VAL_KEPT, RAM_NAME
WORDS: dict[int, tuple[int, str]] = {}
STAGE4_HOOKS: tuple[int, ...] = ()


def setup(ring: dict) -> None:
    """Take the ring's configuration (its build.py globals)."""
    globals().update({k: v for k, v in ring.items() if k.isupper() and not k.startswith("_")})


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
    A00A (0x3C-0x41) and the ring's other kept services (SVC_KEPT); removes HID (0x0C-0x33: no
    pairing, no Apple/ANCS); adds LibRing at LIB_START."""
    sv = stock_values(stock)

    # LibRing service: handle plan
    h = LIB_START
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

    # CCCD ("report") table: slot = notify index; 7 = FF01, 8 = B003, (SR16: 9 = 0BC2), used by the stock code
    rep = [
        (0x1801, 0x2A05, 0x000A, 0x000B),   # 0 Service Changed
        *[(0, 0, 0, 0)] * 6,                # 1-6 HID (removed; kept empty so the stock slots stay put)
        *REP_KEPT,                          # 7.. PixArt OTA, RWFit (, vendor 0x0BC0)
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

    svc_tbl = (b"".join(svc16(*k) for k in SVC_KEPT)
               + struct.pack("<BHHH", 0x17, hdl["svc"], 0x2800, 0xFFFF) + UUID_SVC)

    def chr16(d, p, v, u):
        return struct.pack("<BHHBHH", 10, d, 0x2803, p, v, u)

    sc = stock_chars(stock)   # kept characteristics: copied from the stock table, unchanged
    chr_tbl = b"".join(sc.get(v, b"") for _d, _p, v, _u in CHR_KEPT)
    if chr_tbl != b"".join(chr16(*k) for k in CHR_KEPT):
        raise RuntimeError(f"stock characteristic table differs from the expected {NAME} one")
    for name, u, props, val, decl, valh, cccd in plan:
        chr_tbl += struct.pack("<BHHBH", 0x18, decl, 0x2803, props, valh) + u
    chr_tbl += struct.pack("<BHHBHH", 10, 0xFFFF, 0, 0, 0xFFFF, 0)

    def val16(h_, perm, u, val):
        return struct.pack("<HHBH", 7 + len(val), h_, perm, u) + val

    def val128(h_, perm, u, val):
        return struct.pack("<HHB", 21 + len(val), h_, perm) + u + val

    val_tbl = (val16(0x03, 0x10, 0x2A00, RAM_NAME)               # max read length (RAM name)
               + val16(0x05, 0x10, 0x2A01, b"\x00\x00")         # appearance: none (was mouse)
               + b"".join(sv[k] for k in VAL_KEPT))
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
    """(4-byte commit prefix, flags bit 0 = uncommitted changes in <ring>/patch/ or shared/pixart/patch/, text)."""
    try:
        h = subprocess.run(["git", "-C", str(HERE), "rev-parse", "HEAD"], capture_output=True,
                           text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(HERE), "status", "--porcelain", "--", ".", str(PIXART)],
                               capture_output=True, text=True, check=True).stdout.strip()
        return int(h[:8], 16), (1 if dirty else 0), h[:7] + ("+" if dirty else "")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return 0, 0x02, "unknown"


SKIP_HOOKS: set[int] = set()   # debug variants (--skip-hook): hook sites left stock
EXTRA_DEFINES: dict[str, int] = {}   # debug variants: extra -D flags
APP_MAIN = ""                        # stage 4 (SR16): app source (default ../app/main.c), build.py --app FILE


def hooks_for(stage: int) -> dict:
    return {o: v for o, v in HOOKS.items()
            if (stage >= 3 or o in STAGE_HOOKS[stage]) and o not in SKIP_HOOKS
            and (o not in STAGE4_HOOKS or stage >= 4)}


def build(stock: bytes, stage: int = 3) -> tuple[bytes, dict, dict[str, int]]:
    if len(stock) != STOCK_SIZE or not hashlib.sha256(stock).hexdigest().startswith(STOCK_SHA256):
        raise RuntimeError(f"not the stock {NAME} image (size/sha256)")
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
    ap = argparse.ArgumentParser(description=DOC, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stage", type=int, choices=range(1, MAX_STAGE + 1), default=3,
                    help="1: LibRing service + name + battery + diagnostics, 2: + accelerometer, 3: + PPG"
                         + (", 4: + app (app/main.c)" if MAX_STAGE >= 4 else ""))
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
    stock = STOCK_PATH.read_bytes()
    img, meta, syms = build(stock, a.stage)
    meta["skip_hooks"] = a.skip_hook
    print(f"stage {a.stage}: built {meta['image_size']} B (patch {meta['patch_size']} B, ends {meta['image_end']}, "
          f"{meta['headroom_to_0x30000']} B below 0x30000; always-on part ends {meta['always_on_end']}, "
          f"{meta['headroom_to_0x2F000']} B below 0x2F000), GATT spare {int(meta['gatt']['spare'], 16)} B, "
          f"version {meta['version']}, sum16 {meta['sum16']}")
    report = {"build": meta}
    if not a.no_verify:
        sys.path.insert(0, str(HERE))
        import verify  # noqa: E402  (the ring's verify.py; needs unicorn + capstone)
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

