# SR16 display (from stock fw 2.5.5) — found 2026-12-08

Nobody seems to have documented it online: no teardown, no FCC photos, no repo. Everything below
comes from the 2.5.5 image (`stock_fw/`), found by looking for code that SY01 2.1.4/2.5.9 don't have.

## What it is
- **Charlieplexed LED matrix**, driven straight from GPIOs (no driver chip, no SPI/I2C).
- **175 LEDs** = **5 character cells × (5 columns × 7 rows)** = 25 × 7 dots.
- **14 GPIO pins**: P00 P01 P12 P14 P16 P18 P19 P21 P22 P23 P24 P25 P28 P30.
  - The SY01 uses 7 of them: P00 P01 P21 P22 P24 P25 P30 (its table: 0x2d4a6 in 2.5.9, 74 entries).
- **One LED lit at a time** (same scheme as the SR08 / SY01).
- Stock UI text: "STEP %d", "SLEEP %02d:%02d", "HR%3d", "SPO2", "%02d:%02d %02d-%02d",
  "FIND PHONE LONG PRESS IN", " LCD OFF" (0x1a08b..0x1aad8).

## Code (2.5.5 addresses)
| What | Address | Notes |
|---|---|---|
| LED pin table | 0x1002B6BF | 175 × (anode, cathode) bytes, index `cell*70 + row*10 + col*2` |
| Same table (2nd copy) | 0x1002B821 | identical bytes; used for the 180° flipped view |
| `led_on(cell,row,col)` | 0x1001A2CC | flip flag → uses `(4-cell, 6-row, 4-col)` with the 1st table |
| pins → idle | 0x1001A258 | all 14 pins through 0x1001CC38(pin, 0) |
| GPIO drive | 0x10016504(pin, level) | anode ← 1, cathode ← 0 |
| GPIO release | 0x10016360(pin, 1, 0) | back to idle after the on-time |
| LED on-time delay | 0x10019CC0 | called between drive and release |
| scan loop | 0x1001A7A8 | one cell per pass: 7 rows × 5 cols, then delay 0x14 (0x1001E27C) |
| test pattern | 0x1001A69C / 0x1001A6E0 | walk every LED / light whole cells |
| framebuffer | 0x20002C9C | 175 bytes, **1 byte per dot** (1 = on), `fb[row*25 + cell*5 + col]` |

- The framebuffer base comes from the literal 0x20002C04 (+0x98); the scan state struct's
  field +0x24 is the current cell.
- Font: not found yet (not a classic 5×7 column font). Glyphs are probably expanded into the
  byte-per-dot framebuffer by the text code near the strings above.

## LED map (anode>cathode), normal orientation
```
cell 0:
  row 0  P18>P14  P14>P18  P14>P23  P18>P23  P30>P18
  row 1  P18>P28  P14>P28  P14>P00  P18>P00  P30>P14
  row 2  P18>P30  P14>P30  P14>P25  P18>P25  P30>P28
  row 3  P18>P22  P14>P22  P14>P24  P18>P24  P30>P22
  row 4  P18>P01  P14>P01  P14>P16  P18>P16  P30>P01
  row 5  P18>P21  P14>P21  P14>P12  P18>P12  P30>P21
  row 6  P18>P19  P14>P19  P16>P18  P12>P18  P30>P19
cell 1:
  row 0  P28>P18  P30>P23  P28>P23  P22>P18  P01>P18
  row 1  P28>P14  P30>P00  P28>P00  P22>P14  P01>P14
  row 2  P28>P30  P30>P25  P28>P25  P22>P30  P01>P30
  row 3  P28>P22  P30>P24  P28>P24  P22>P28  P01>P28
  row 4  P28>P01  P30>P16  P28>P16  P22>P01  P01>P22
  row 5  P28>P21  P30>P12  P28>P12  P22>P21  P01>P21
  row 6  P28>P19  P16>P28  P12>P28  P22>P19  P01>P19
cell 2:
  row 0  P22>P23  P01>P23  P21>P18  P19>P18  P21>P23
  row 1  P22>P00  P01>P00  P21>P14  P19>P14  P21>P00
  row 2  P22>P25  P01>P25  P21>P30  P19>P30  P21>P25
  row 3  P22>P24  P01>P24  P21>P28  P19>P28  P21>P24
  row 4  P22>P16  P01>P16  P21>P22  P19>P22  P21>P16
  row 5  P22>P12  P01>P12  P21>P01  P19>P01  P21>P12
  row 6  P16>P22  P12>P22  P21>P19  P19>P21  P16>P21
cell 3:
  row 0  P19>P23  P23>P18  P00>P18  P23>P19  P00>P19
  row 1  P19>P00  P23>P14  P00>P14  P23>P00  P00>P23
  row 2  P19>P25  P23>P30  P00>P30  P23>P25  P00>P25
  row 3  P19>P24  P23>P28  P00>P28  P23>P24  P00>P24
  row 4  P19>P16  P23>P22  P00>P22  P23>P16  P00>P16
  row 5  P19>P12  P23>P01  P00>P01  P23>P12  P00>P12
  row 6  P12>P21  P23>P21  P00>P21  P12>P23  P12>P30
cell 4:
  row 0  P25>P18  P24>P18  P25>P19  P24>P19  P16>P14
  row 1  P25>P14  P24>P14  P25>P00  P24>P00  P16>P00
  row 2  P25>P30  P24>P30  P25>P23  P24>P23  P16>P30
  row 3  P25>P28  P24>P28  P25>P24  P24>P25  P16>P19
  row 4  P25>P22  P24>P22  P25>P16  P24>P16  P16>P23
  row 5  P25>P01  P24>P01  P25>P12  P24>P12  P16>P01
  row 6  P25>P21  P24>P21  P12>P16  P16>P12  P16>P25
```

## Why it matters for LibRing
- The LibRing patch can draw on the SR16 by writing the **framebuffer** (0x20002C9C) and letting the
  stock scan show it: no new driver code needed.
- Or call `led_on` (0x1001A2CC) directly, as the SR08 LED-sensing work does with single LEDs.
- To check live: the row/column order seen from the outside, and which orientation is the default.
