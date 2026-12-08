# SY01 stock 2.1.4: OTA receiver and flash (static analysis, 2026-12-04)

Image: `stock_fw/PR07V21_SY01_30330000_V2.1.4_HBAT_20250807.bin`, linked at 0x10000000.
Tags: [H] read in code, [M] medium, [G] guess.

## ROM calls (the image only wraps them, IRQs off)
- 0x5359 flash_read(addr, len, buf), 0x53C1 flash_write(addr, len, buf), 0x5443 flash_erase(addr, 1) = one 4 KB sector.
- 0x4A7B ota_finish(0, extra_ptr, size, sum16): **bank switch**, called on 0x18. What it checks: unknown (no ROM dump).
- 0x46F7 system reset. 0x13E7 after settings rewrite ([G] cache flush).
- Flash addresses come from a ROM-filled descriptor at RAM 0x200005ED (pointer at 0x20002518+0xC):
  D+0x0A boot record, D+0x10 bank A, D+0x14 bank B, D+0x18 settings sector, D+0x20 a table, D+0x24 user data start.
  Physical addresses are **not** in the .bin.

## Receiver [H]
- GATT write handler 0x1000C068 (event 0x200), by UUID:
  FF01 → ota_rx(d, len, 0) 0x1001B26C (data or command); FF02 → ota_rx(…, 1) (command); FF03 → ota_rx(…, 1) + reset state 0x1001B514.
- Replies: notify = short raw 3 bytes; GATT **read of FF01** (0x1000BD54 → 0x1001B564) = buffer at 0x20002984, `0E len+1 op payload` (built by 0x1000C04C).
- OTA state struct 0x20002074 (fn pointers set by 0x1001B468).
- Data path: flag==0 and bytes left in object (+0x28) and offset (+0x2C) < total (+0x20). Packets > chunk (+6) dropped silently.
  Queued in a ring buffer, processed in main loop (0x10013C10 → 0x1001B63C → 0x1001B338).
  **Queue full → `b .` with IRQs off at 0x1001B2B4 = permanent hang.**
- Before INIT, everything except 0x10 and 0x27 is ignored.

| Op | Request | Ring action | Reply |
|---|---|---|---|
| 0x10 | `10` | 0x10014084: OTA active | read `0E 02 10 00` |
| 0x27 | `27 size:u32` | 0x100140A4: stores size (no check), ring buffer, conn interval 12.5 ms / 4 s timeout, inactivity timer | read `0E 10 27 00 01 objs_done:u16 sum_at_obj_start:u16 00100000:u32 chunk:u16 prn:u16 01` |
| 0x25 | `25 off:u32 objsz:u32` | notify `25 ?? ??` at once; then queued 0x10014060: erase 1 sector at inactive_base+off (0x1001DB4C). No checks. | notify |
| data | raw | 0x10014154: write min(len, left) at inactive_base+offset, sum16 += bytes | notify `17 sumL sumH` after PRN packets / object end / image end |
| 0x18 | `18 size:u32 sum:u16` | queued 0x10014110: ROM 0x4A7B(0, &cmd[7], size, sum) | read `0E 02 18 00` ok / `0E 02 18 FF` fail; notify `18 ?? ??` **always** |
| 0x22 | `22 00` | 0x1000FA58: save user data, reset timer (40000, [G] 40 s; 1 s after disconnect) | none |
| 0x23 | `23` | read active bank boot record | read `0E 09 23 00 ver[5] sum16` [G fields] |
| 0x28 | `28` | rewind to last finished object | none |
| 0x29 | `29 n` | n=2/3 reset path, n=1 0x1001D32C [G disconnect] | none |
| others (11,16,17,19,20,21,24,26) | | ignored | |

- chunk = (MTU−3) & ~3, max 100. Slots n = 256 / (8 + max(chunk, 23)); **PRN = n−1** (MTU 247 → chunk 100, PRN 1; MTU 23 → chunk 20, PRN 7).

## Banks [H unless noted]
- Boot record (87 B): [0] active flag (0 = A, 1 = B), then two 43-B entries {name[32], ver[5], size u32, sum16} [G meanings].
- Init 0x1001D230 copies record[0] to 0x20002518[7]; writes go to the **other** bank (0x1001CBFC write, 0x1001DB4C erase).
- The image never compares its running sum with the 0x18 sum; only the app checks the 0x17 sums.
- 0x1001D3AC maps 0x10xxxxxx → (addr & 0xFFFFFF) + active bank base: **active bank appears at 0x10000000, always link there.**
- 0x31000 stride: not verifiable statically.

## Bootloader / fallback
- No bootloader in the image (reset → SystemInit 0x10009D0C → main 0x1001AD08); boot selection in ROM.
- **No rollback found** (no boot counter, no confirm step). A crashing image = SWD recovery.
- Interrupted OTA is safe: active bank + boot record untouched until 0x18; disconnect (0x1001340C, event bit 4) or ~10 ticks idle (0x1000F138, counter 0x200022C0) resets OTA state.

## Must not be overwritten
Boot record, settings sector (ten 50-B records, last word +0xFFC read at boot by 0x1000C658), D+0x20 table, user data D+0x24..D+0x10. Only safe if offset+size ≤ bank size (ring does not enforce).

## Flasher rules
- Size ≤ bank size; offsets 4 KB aligned and < image size.
- ≤ PRN chunks of ≤ chunk bytes, then wait for `17`.
- Short delay after the `25` notify (erase runs later; early data is parsed as commands).
- Read FF01 for `0E 02 18 00` before sending 0x22.

## Patched image must keep
- Link 0x10000000, vector table and reset path.
- Whole OTA path: FF00/FF01 (read+write+notify+CCCD), 0x1000C068, ota_rx, buffers 0x20002984/0x20002998, main loop 0x10013C10, deferred processor, ROM wrappers.
- Boot-record read at init (0x1001D230 → 0x20002518[7]); without it OTA erases the **running** bank.
- ROM-owned RAM ~0x20000000–0x20000800 (descriptor 0x200005ED); structs 0x20002518, 0x20002914.
- Advertising and disconnect → OTA reset.
