#!/usr/bin/env python3
"""Map addresses between RWFit PixArt (PAR2860) firmware images by masked code matching.

  fwmatch.py validate          # 2.5.9 -> 2.1.4 on the pairs hand-checked in SY01/patch (ground truth)
  fwmatch.py map               # 2.5.9 -> SR16 2.5.5 and 2.1.4 -> SR16 2.5.5, cross-checked

Images are loaded at 0x10000000. Code is compared as Thumb halfword tokens, with the parts that move
between builds masked: BL offsets, LDR-literal / ADR offsets. Each address is located by sliding a
window of the reference code over the target image (best score + gap to the second best).
RAM / flash-data addresses are mapped through the literals that point at them: the LDR that loads
the literal is located in the target, and its literal is read there (votes over every reference).
Run with the sy01-patch conda env (numpy). Images: ../stock_fw, ../../SY01/stock_fw (git-ignored).
"""
import re, struct, sys
from collections import Counter
from pathlib import Path
import numpy as np

BASE = 0x10000000
HERE = Path(__file__).resolve().parent
SR16 = HERE.parent
IMG = {
    "259": SR16.parent / "SY01/stock_fw/SY01_30330200_V2.5.9.bin",
    "214": SR16.parent / "SY01/stock_fw/PR07V21_SY01_30330000_V2.1.4_HBAT_20250807.bin",
    "255": SR16 / "stock_fw/SR16_30380000_V2.5.5.bin",
}
PATCH_C = (SR16.parent / "SY01/patch/sy01_patch214.c",   # SY01 addresses (#define ... /* [2.5.9] */)
           SR16.parent / "shared/pixart/patch/core.c")          # hook sites (HOOK_X 2.1.4 [2.5.9])


class Image:
    def __init__(self, path):
        self.b = Path(path).read_bytes()
        n = len(self.b) // 2
        h = np.frombuffer(self.b[: n * 2], "<u2").astype(np.int32)
        self.h = h
        t = h.copy()
        bl1 = (h >= 0xF000) & (h < 0xF800)
        nxt = np.zeros_like(bl1)
        nxt[:-1] = h[1:] >= 0xF800
        isbl = bl1 & nxt
        second = np.zeros_like(isbl)
        second[1:] = isbl[:-1]
        t[isbl] = 0x1F000
        t[second] = 0x1F001
        ldr = ((h & 0xF800) == 0x4800) & ~second & ~isbl
        t[ldr] = 0x14800 | (h[ldr] >> 8)
        adr = ((h & 0xF800) == 0xA000) & ~second & ~isbl
        t[adr] = 0x1A000 | (h[adr] >> 8)
        self.t, self.isbl, self.ldr = t, isbl, ldr

    def u32(self, off):
        return struct.unpack_from("<I", self.b, off)[0]

    def bl_target(self, off):
        i = off // 2
        if not self.isbl[i]:
            return None
        hi, lo = int(self.h[i]), int(self.h[i + 1])
        imm = ((hi & 0x7FF) << 12) | ((lo & 0x7FF) << 1)
        if imm & 0x400000:
            imm -= 0x800000
        return off + 4 + imm

    def ldr_literal(self, off):
        """LDR Rt,[PC,#imm] at off -> (Rt, literal offset, value) or None."""
        i = off // 2
        if not self.ldr[i]:
            return None
        hw = int(self.h[i])
        lit = ((off + 4) & ~3) + (hw & 0xFF) * 4
        if lit + 4 > len(self.b):
            return None
        return (hw >> 8) & 7, lit, self.u32(lit)


def window_match(ref, tgt, start, length):
    """Slide ref tokens [start, start+length) (byte offsets) over tgt. -> (pos, score, second)."""
    i0, w = start // 2, length // 2
    if i0 < 0 or i0 + w > len(ref.t):
        return None
    pat = ref.t[i0 : i0 + w]
    n = len(tgt.t) - w + 1
    score = np.zeros(n, np.int32)
    for k in range(w):
        score += tgt.t[k : k + n] == pat[k]
    best = int(np.argmax(score))
    s1 = int(score[best])
    masked = score.copy()
    masked[max(0, best - 8) : best + 8] = 0
    s2 = int(masked.max())
    return best * 2, s1 / w, s2 / w


def map_code(ref, tgt, off, kind):
    """Code address (function start or instruction site) -> (target offset, score, second)."""
    cands = []
    if kind == "func":
        m = window_match(ref, tgt, off, 96)
        if m:
            cands.append((m[0], m[1], m[2]))
    m = window_match(ref, tgt, off - 48, 96)
    if m:
        cands.append((m[0] + 48, m[1], m[2]))
    m = window_match(ref, tgt, off - 24, 48)
    if m:
        cands.append((m[0] + 24, m[1], m[2]))
    return max(cands, key=lambda c: c[1] - c[2])


def mem_imm(hw):
    """Thumb-1 load/store/add with immediate -> (class, Rn, offset) or None."""
    top5 = hw >> 11
    if top5 in (0x0C, 0x0D):                   # STR/LDR Rt,[Rn,#imm5*4]
        return ("w", (hw >> 3) & 7, ((hw >> 6) & 31) * 4)
    if top5 in (0x0E, 0x0F):                   # STRB/LDRB
        return ("b", (hw >> 3) & 7, (hw >> 6) & 31)
    if top5 in (0x10, 0x11):                   # STRH/LDRH
        return ("h", (hw >> 3) & 7, ((hw >> 6) & 31) * 2)
    if top5 == 0x06:                           # ADDS Rd,#imm8
        return ("a", (hw >> 8) & 7, hw & 0xFF)
    if (hw >> 9) == 0x0E:                      # ADDS Rd,Rn,#imm3
        return ("a", (hw >> 3) & 7, (hw >> 6) & 7)
    return None


def field_uses(img, site, rt, n=8):
    """Instructions after the LDR at site that use rt + immediate -> [(delta, class, off)]."""
    out = []
    for k in range(1, n + 1):
        o = site + 2 * k
        if o // 2 >= len(img.h) or img.isbl[o // 2]:
            break
        m = mem_imm(int(img.h[o // 2]))
        if m and m[1] == rt:
            out.append((2 * k, m[0], m[2]))
    return out


def map_data(ref, tgt, addr, span=0x300):
    """RAM / flash data address -> vote over the literals that point at it, directly (3 votes)
    or through a field access base+imm right after the load (2 votes, base and imm read in the
    target). Only when neither exists: a base just below, offset kept (1 vote each, weak)."""
    votes, weak = Counter(), Counter()
    for i in np.nonzero(ref.ldr)[0]:
        r = ref.ldr_literal(int(i) * 2)
        if not r:
            continue
        rt, lit, v = r
        if not (addr - span <= v <= addr):
            continue
        site = int(i) * 2
        pos, sc, s2 = map_code(ref, tgt, site, "site")
        if sc < 0.75:
            continue
        r2 = tgt.ldr_literal(pos)
        if not r2 or r2[0] != rt:
            continue
        v2 = r2[2]
        if v == addr:
            votes[v2] += 3
            continue
        hit = False
        tuses = {d: (c, off) for d, c, off in field_uses(tgt, pos, r2[0])}
        for d, c, off in field_uses(ref, site, rt):
            if v + off == addr and d in tuses and tuses[d][0] == c:
                votes[v2 + tuses[d][1]] += 2
                hit = True
        if not hit:
            weak[v2 + (addr - v)] += 1
    return votes if votes else weak


def items_from_patch():
    """(name, kind, a214, a259) from the [0x...] notes of the SY01 patch (SY01/patch + shared/pixart/patch/core.c)."""
    out = []
    for line in "\n".join(p.read_text() for p in PATCH_C).splitlines():
        for m in re.finditer(r"(HOOK_\w+) (0x[0-9A-Fa-f]{8}) \[(0x[0-9A-Fa-f]{8})\]", line):
            out.append((m.group(1), "site", int(m.group(2), 16), int(m.group(3), 16)))
        m = re.match(r"#define (\w+)\s+\(\(.*?\)(0x[0-9A-Fa-f]{8})u\)\s*/\*\s*\[(0x[0-9A-Fa-f]{8})\]", line)
        if m:
            a214, a259 = int(m.group(2), 16), int(m.group(3), 16)
            if a214 >= 0x20000000:
                kind = "ram"
            elif m.group(1).startswith("FLASH_"):
                kind = "data"
            else:
                kind, a214, a259 = "func", a214 & ~1, a259 & ~1
            out.append((m.group(1), kind, a214, a259))
    return out


def map_item(ref, tgt, kind, a):
    if kind in ("func", "site"):
        pos, sc, s2 = map_code(ref, tgt, a - BASE, kind)
        return BASE + pos, sc, s2, None
    votes = map_data(ref, tgt, a)
    if not votes:
        return None, 0, 0, votes
    (best, n), *rest = votes.most_common()
    return best, n, (rest[0][1] if rest else 0), votes


def fmt(kind, a, sc, s2):
    if a is None:
        return "     ---     "
    q = f"{sc:.2f}/{s2:.2f}" if kind in ("func", "site") else f"{sc}v/{s2}v"
    return f"0x{a:08X} {q}"


def site_check(ref, tgt, a_ref, a_tgt, ref_to_tgt):
    """Hook sites are BLs: the target must be a BL too, to the mapped callee."""
    c_ref = ref.bl_target(a_ref - BASE)
    c_tgt = tgt.bl_target(a_tgt - BASE)
    if c_ref is None:
        return "ref not BL"
    if c_tgt is None:
        return "NOT BL"
    exp = ref_to_tgt(c_ref)
    return "callee ok" if exp == c_tgt else f"callee 0x{BASE + c_tgt:08X} vs 0x{BASE + exp:08X}"


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "map"
    im = {k: Image(p) for k, p in IMG.items()}
    items = items_from_patch()
    good = 0
    if cmd == "validate":
        ref, tgt = im["259"], im["214"]
        cache = {}

        def r2t(off):
            if off not in cache:
                cache[off] = map_code(ref, tgt, off, "func")[0]
            return cache[off]

        for name, kind, a214, a259 in items:
            got, sc, s2, _ = map_item(ref, tgt, kind, a259)
            ok = got == a214
            good += ok
            extra = site_check(ref, tgt, a259, got, r2t) if kind == "site" and got else ""
            print(f"{'OK ' if ok else 'BAD'} {name:22s} {kind:4s} 2.5.9 0x{a259:08X} -> {fmt(kind, got, sc, s2)}"
                  f"  (true 0x{a214:08X}) {extra}")
        print(f"\n{good}/{len(items)} found exactly")
        return
    # map: both references -> SR16 2.5.5
    tgt = im["255"]
    caches = {"259": {}, "214": {}}

    def r2t_of(k):
        def f(off):
            c = caches[k]
            if off not in c:
                c[off] = map_code(im[k], tgt, off, "func")[0]
            return c[off]
        return f

    print(f"{'name':22s} kind {'from 2.5.9':24s} {'from 2.1.4':24s} agree  check")
    for name, kind, a214, a259 in items:
        g1, s1, t1, _ = map_item(im["259"], tgt, kind, a259)
        g2, s2, t2, _ = map_item(im["214"], tgt, kind, a214)
        agree = g1 is not None and g1 == g2
        good += agree
        chk = site_check(im["259"], tgt, a259, g1, r2t_of("259")) if kind == "site" and g1 else ""
        print(f"{name:22s} {kind:4s} {fmt(kind, g1, s1, t1):24s} {fmt(kind, g2, s2, t2):24s} "
              f"{'YES' if agree else 'no ':5s}  {chk}")
    print(f"\n{good}/{len(items)} addresses agree between the two references")


if __name__ == "__main__":
    main()
