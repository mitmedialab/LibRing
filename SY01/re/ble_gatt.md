# SY01 stock 2.1.4: BLE / GATT (static analysis, 2026-12-04)

Tags: [H] read in code, [M] strong inference, [G] guess.

## Architecture [H]
- BLE stack in **mask ROM**; ROM uses RAM 0x20000000–0x20001FFF. ROM entry points used:
  0x3EA1 post event (needs RAM flag 0x20002914 back), 0x28C9 read DB, 0x3C99/0x3CA9/0x3CB9 auth / key size / ATT error rsp,
  0x5359 flash read, 0x4345 short notify, 0x4E2B free TX buffers, 0x4233 L2CAP conn-param update, 0x3E69 set adv + scan rsp, 0x42B3 register event callback.
- ATT dispatcher in flash `FUN_1000535c` (msg type 3): 0x12 Write Req `FUN_10004160`, 0x52 Write Cmd `FUN_10003ff8`, 0x0A Read `FUN_10003de8`, 0x0C Read Blob `FUN_100039c4`, 0x08 Read By Type `FUN_10003b78`, 0x02 Exchange MTU inline.
- Discovery (Read By Group Type, Find Info, Read By Type for 0x2800-0x2803/0x29xx) in ROM (0x2B89 / 0x3CD5 / 0x2C4F / 0x2D4B).
- Hidden handle 0xFEFE: read = 16-B XOR blob, write = 2 B ([G] anti-clone).
- SMP Pairing Request → `FUN_1000b0e8`; LL enc request → `FUN_10004e40`; enc done → `FUN_1000ae04`.

## GATT database [H]
- Registered once in `FUN_10013538` (from main 0x1001AD0E and `FUN_100108e0`): literal 0x1002944C (stored at **0x100135F0**), 4 more pointers by relative adds (+0x66, −0xB, +0x38, +0xE6), then `FUN_1001d3ac(&struct5)`.

| ptr | address | contents |
|---|---|---|
| p0 | 0x1002944C | CCCD table |
| p1 | 0x100294B2 | primary services |
| p2 | 0x100294A7 | empty list (terminator `0a ff ff 00 00 ff ff ff ff 00`) [G included/secondary] |
| p3 | 0x100294DF | characteristic declarations |
| p4 | 0x100295C5 | attribute values |

- `FUN_1001d3ac` stores XIP pointers at RAM 0x20006170..83 (0x20006174 services, 0x2000617C chars, 0x20006180 values), physical copies `(ptr & 0xFFFFFF) + bankBase` into ROM RAM `*(0x20002518+0x18)`, and copies the CCCD table to `*(0x20002518+0x10)+0x2FA` (**count clamped to 20**).
- Handles are explicit; only count field = CCCD count byte; other lists end with markers.
- **CCCD table**: `u8 count`, then 10-B entries `{svc, char, value_handle, cccd_handle, cccd_value}` (u16). Index = notify index. 7 = FF01 (0x36/0x37), **8 = B003 (0x40/0x41)**. Count now 9.
- **Services**: `u8 len, u16 handle, u16 0x2800, u16 end, uuid`. len 0x09 = 16-bit, **0x17 = 128-bit** (`FUN_1001980c`; alias = bytes 12–13). List ends at the record with end 0xFFFF (A00A 0x3C–0xFFFF is last); p3 follows.
- **Chars**: `u8 len 0x0A, u16 decl_handle, u16 0x2803, u8 props, u16 value_handle, u16 uuid`. Terminator handle 0xFFFF at 0x100295BB. `FUN_1001979c(handle, mask)` checks props. 128-bit layout [G] len 0x18, UUID at +8 (ROM reads it).
- **Values**: `u16 rec_len (incl. header), u16 handle, u8 perm, uuid, value[]`. perm bit7 = 128-bit UUID (header 0x15), bit6 = auth (ATT err 5), bit5 = encryption (+ key size bits 0–4 = 16, err 0x0C). Plain 0x10, HID reports 0x70. Static value = max read length; writes never stored here. Terminator `ff ff ff ff` at 0x10029877.
- 128-bit: flash parsing exists but no 128-bit UUID in the image, ROM discovery unproven [M]. **Safer: 16-bit vendor UUID.**

### Recipe to add a service [M]
1. Copy all 5 tables to free flash (relative offsets assume contiguity).
2. Literal 0x100135F0 → new 20-B pointer struct in flash; at 0x10013542 branch to the `bl FUN_1001d3ac` at 0x10013556 with r0 = struct (byte loads, flash OK).
3. A00A end handle 0xFFFF → 0x0041; new service 0x42.. end 0xFFFF.
4. Char decls before the char terminator; value records (+ 0x2902 CCCD) before `ffffffff`.
5. CCCD count 9 → 10 + new entry. Bonded hosts must re-discover.

## Notifications [H]
- **`FUN_1001e99c(u8 cccd_idx, u16 len, u8 *data)`** → 1 sent / 0 dropped. Checks pending counter 0x20002CBC[idx] (0xFF = blocked) and CCCD ≠ 0; calls `FUN_1001d360(1, &entry, len, data)`; pending++.
- `FUN_1001d360`: fails if len+3 > MTU (`FUN_10019f18`). len+3 > 23 → `FUN_10019e98` → `FUN_10019d40(value_handle, data, len)` raw ATT 0x1B via `FUN_1001a068(len+3, cid 4)` (no CCCD check). Else ROM 0x4345 if ROM 0x4E2B reports > 2 free buffers. `FUN_10019cec` = indication.
- B003: `FUN_1000d656(data, len)` = `FUN_1001e99c(8, len, data)`. Parser `FUN_1000d4fc` echoes 0x88 packets. Others: `FUN_1001373c`, `FUN_10013874`, `FUN_10014834`, `FUN_10029390`, `FUN_10029220` (TX-done chunker, MTU−3).
- No pending counter: `FUN_100135f8`, `FUN_10013c1c(idx, len, data)` (e.g. (4, 4, buf) HID report).
- TX done: event 0x400000 → `FUN_1001e8fc`; main loop `FUN_1001e9f0` calls slot txdone_cb.

## Writes [H]
- Write Req/Cmd: find handle in value list, check perm, props via `FUN_1001979c(handle, 8 / 4)` (skipped for 0x2902).
- CCCD write: ROM copy updated, event 0x2000 {svc, handle, value} → `FUN_1001e8a8(handle, value)`: app copy (ptr 0x2000202C), `slot[idx].cccd_cb(value != 0)`.
- Every write: event 0x200 `{u16 svc, u16 char, u16 handle, u16 len, u8 *data}`; byte 0x20002914 = 1 on return suppresses the Write Response.
- App event callback **`FUN_1000c068`** (registered in `FUN_10013538` via `FUN_1001d338({0xC0, 0x1000c069})`; pre-filter `FUN_10005188`). Event 0x200 by char UUID:
  FF01 → `FUN_1001b26c(data, len, 0)` (OTA); FF02 → mode 1; FF03 → mode 1 + `FUN_1001b514`; **other → `FUN_1001e96c(uuid, len, data)`**: 20 slots × 16 B at **0x20002B7C** `{u16 idx, u16 uuid, cccd_cb, write_cb, txdone_cb}`.
- Register: **`FUN_1001e948(idx | uuid<<16, cccd_cb, write_cb, txdone_cb)`**; only caller `FUN_10029264` (from `FUN_1001e930`): slot 8 uuid 0xB002, cccd_cb 0x100291F5 (`FUN_1000f230` conn params + `FUN_10010aec(1)`), write_cb 0x10029209 → `FUN_1000d4fc(data, len)`, txdone 0x10029221. **Slot index = CCCD index.**
- Reads: event 0x100 {svc, char, handle, offset} → `FUN_1000bd54`, reply `FUN_1001d5b4(len, ptr)`: FF01 OTA status, 0x2A00 RAM name 0x20004938, handle 0x41 2 B config, handle 0x10 report map alt 0x1002987B (0x88 B), 0x2A04 {150, 150, 0, 400}; else static value.

## Advertising [H]
- Start `FUN_10013328` = `FUN_1000be10` (build) + `FUN_1001d120` (params: ADV_IND, ch map 7, interval field 1000) + `FUN_1001d1cc` (enable).
  Interval: `movs r2,#125; lsls r2,#3` at **0x10013336** (imm8 ×8); converted `x*6250/5795 + 1` ([G] ms).
- `FUN_1000be10`: reversed MAC → scan rsp +9..+0xE, model "30330000" at +0x12; appends `[len+1][09][name]` after adv data (adv len u16 at 0x20002028 = 9; total ≤ 31); ROM 0x3E69(adv 0x2000203B, len, scan rsp 0x2000205A, len 0x1A from 0x2000202A).
- Adv data `02 01 06 | 05 02 0a a0 0d 18`; raw literals in the compressed .data at **flash 0x1002A86A** (scan rsp from 0x1002A874): **same-length edits in place**; other lengths need a runtime patch or recompression (`decomp.py`).
- Name: RAM 0x20004938 (≤ 18 B; len +0x12, OR-checksum +0x13, magic 0x33300000 +0x14), saved at data_base+0xE200 (`FUN_1000d7d4`). Default via `FUN_1000d764`: **"SY01" at 0x1000D7CC** (8-B slot, ≤ 7 chars), **length from `movs r0,#4` at 0x1000D7BE**. A vendor command sets it at runtime (≤ 16 chars, `FUN_10012230` ~0x10012F6C, command ID not traced). "PixArt BLE Keyboard" is overridden by the read handler.

## Connection [H]
`FUN_1000c068`: event id u32 at msg+1, data at msg+5.
- 2 connected: `FUN_1001c70a(0xB9)` local MTU 185 and **the ring sends Exchange MTU Request (185)** (`FUN_1001a934`); 0x20002025 = 1; `FUN_1000c6c0` sets a bit in 0x20002006.
- 4 disconnected: `FUN_1001e128`, callback(4). 1: callback(1) [G adv]. 0x4000: callback(0x20) [M enc done]. 0x8000: conn params {150, 153, 0, 400}. 0x800000 after MTU exchange.
- Peer MTU request answered inline, smaller adopted; `FUN_1001c778(0xB9)` clamps 23..512.
- Conn params via `FUN_1001d31c(&{min, max, lat, to})` → ROM 0x4233: `FUN_1000f214` {10,10,0,400} OTA; `FUN_1000f230` {10,20,30,500} B003 notify on; `FUN_1000f24c` {150/100, same, 0, 400} slow.

## Pairing / HID
- Only HID attrs (handles 0x1A–0x2F, perm 0x70) need security → ATT err 5 → hosts pair. FF00 / A00A = 0x10. [H]
- Global security flag 0x2000251D = 0, never written. SMP request accepted when 0x2000251B == 0 or 0x2000251C != 0 (set while discoverable) → accepted; key size ≤ 6 rejected. No Security Request sent [M].
- After re-encryption with a bonded peer, `FUN_1000ae04` sets every CCCD to 3 and replays events [M].
- HID markers: service 0x1812, Appearance 0x03C2 (mouse, handle 5). **No pairing prompt [G]: drop HID or set perms 0x10.**

## Free space
- Flash [M]: no size/CRC field; append after 0x1002AB68. If bank = 0x31000: 0x6498 = 25,752 B free [G]. User data sits **below** bank A (`FUN_10019dc0`). Max OTA size checked by a ROM callback (unknown).
- RAM [M]: .bss ends at initial SP 0x20007688; highest literal-referenced .bss object 0x20006F58 (~0x24 B) → stack ~0x20006F80–0x20007688 (~0x700 B) [G]. RAM above 0x20007688: unknown, don't use untested. Callback slots 0x20002B7C are scanned: not scratch.

## Side note
The ring sends its own MTU request right after connecting, and discovery is in ROM: may relate to "bleak sees 0 services" (or simply the phone holding the link).
