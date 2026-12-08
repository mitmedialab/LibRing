# SR16 2.5.5 address map (2026-12-08)

Every address the SY01 LibRing patch (`../../SY01/patch/`, written for SY01 2.1.4, with the
2.5.9 equivalents in `[...]`) needs, found in **SR16 30380000 2.5.5** (`../stock_fw/`).

Method: `../tools/fwmatch.py` (masked Thumb code matching + literal/field votes).
- Validated on the hand-checked 2.5.9 -> 2.1.4 pairs: code 28/29 exact, RAM 11/13, 39/42 total
  (misses = 2 weak RAM votes + HOOK_ACC_TICK, where 2.1.4 really differs).
- For SR16: mapped from 2.5.9 and from 2.1.4 independently: 37/42 agree; the 5 others checked by
  hand (`../tools/thumbdis.py`, `../tools/callers.py`). Final column = 2.5.9-based result.

| Name | SY01 2.1.4 | SY01 2.5.9 | **SR16 2.5.5** | How sure |
|---|---|---|---|---|
| RAM_BLE_CONN | 0x20002025 | 0x2000202D | **0x2000202D** | 32 votes from 2.5.9 (2.1.4 weak) |
| RAM_SR_LEN | 0x2000202A | 0x20002032 | **0x20002032** | 32 votes from 2.5.9 (2.1.4 weak) |
| RAM_REP_TBL_PTR | 0x2000202C | 0x20002034 | **0x20002034** | both agree |
| RAM_BATT_PCT | 0x200021C5 | 0x200021CF | **0x200021CF** | both agree |
| RAM_BATT_MV | 0x200021C6 | 0x200021D0 | **0x200021D0** | both agree |
| RAM_BATT_CHG | 0x2000229E | 0x200022A2 | **0x200022E2** | both agree |
| RAM_ACC_STATE | 0x200023F0 | 0x200023F8 | **0x20002430** | both agree (idle cnt: +0x0B as 2.5.9, check) |
| RAM_HX3918_ID | 0x2000246B | 0x20002484 | **0x200024BB** | both agree |
| RAM_HX_MODE_CACHE | 0x20002483 | 0x2000249F | **0x200024D7** | both agree |
| RAM_PXI_CFG | 0x20002518 | 0x20002630 | **0x20002544** | both agree |
| RAM_ACC_CTX | 0x200025B4 | 0x200026CC | **0x200025E0** | both agree |
| RAM_DEV_NAME | 0x20004938 | 0x20004DA8 | **0x20004EF2** | both agree |
| FLASH_ACC_TIMER_PP | 0x10029C4C | 0x1002D05C | **0x1002C838** | both agree |
| STOCK_GET_BLE_ADDR | 0x1001D220 | 0x1001FA10 | **0x1001E8FC** | by hand: same wrapper (blx ROM 0x3DD7), 5 callers |
| STOCK_SET_ADV_DATA | 0x1001D110 | 0x1001F900 | **0x1001E7EC** | both agree, 1.00 |
| STOCK_ATT_READ_RSP | 0x1001D5B4 | 0x1001FDC8 | **0x1001ECB4** | both agree |
| STOCK_NOTIFY_SLOT | 0x100135F8 | 0x10014508 | **0x1001416C** | both agree |
| STOCK_GET_MTU | 0x10019F18 | 0x1001B9C8 | **0x1001B35C** | both agree |
| STOCK_ATT_READ | 0x1000BD54 | 0x1000ABB8 | **0x1000A8C4** | both agree |
| STOCK_ATT_WRITE | 0x1001E96C | 0x100217F8 | **0x100204E4** | both agree |
| STOCK_ACC_SET_MODE | 0x10005F48 | 0x10003630 | **0x10003498** | both agree, 1.00 |
| STOCK_TIMER_CREATE | 0x10010E9C | 0x1001150C | **0x10011250** | both agree |
| STOCK_TIMER_START | 0x10010F2C | 0x1001159C | **0x100112E0** | both agree |
| STOCK_TIMER_STOP | 0x10010FC8 | 0x10011638 | **0x1001137C** | both agree |
| STOCK_HX_I2C_WRITE | 0x10006254 | 0x1000393C | **0x100037A4** | both agree, 1.00 |
| STOCK_HX_I2C_READ | 0x10006206 | 0x100038EE | **0x10003756** | both agree, 1.00 |
| STOCK_HX_INIT | 0x1001569A | 0x10016E3E | **0x1001681A** | both agree |
| STOCK_HX_SET_MODE | 0x10017354 | 0x10018B04 | **0x100184B8** | both agree, 1.00 |
| STOCK_DELAY_MS | 0x1001CD9C | 0x1001F32C | **0x1001E274** | both agree |
| STOCK_CONN_PARAM | 0x1001D31C | 0x1001FB30 | **0x1001EA1C** | 1.00 |
| GATT parse (FUN_10013538) | 0x10013538 | 0x10014418 | **0x10014088** | = friend's "0x14418 sets up BLE" |
| HOOK_BOOT | 0x1001AD32 | 0x1001C7E2 | **0x1001C176** | both agree, callee ok |
| HOOK_ADV_SET | 0x1000BEAE | 0x1000AD2E | **0x1000AA3A** | both agree, callee ok |
| HOOK_ATT_READ | 0x1000C138 | 0x1000AFC6 | **0x1000ACD6** | both agree, callee ok |
| HOOK_ATT_WRITE | 0x1000C194 | 0x1000B022 | **0x1000AD32** | both agree, callee ok |
| HOOK_MAIN_LOOP | 0x1001ADD0 | 0x1001C890 | **0x1001C224** | both agree, callee ok |
| HOOK_DISCONNECT | 0x1000C0BC | 0x1000AF3C | **0x1000AC48** | by hand: same code; callee 0x1001FC24 also accepts state 0x1E |
| HOOK_CCCD | 0x1000C09E | 0x1000AF1E | **0x1000AC2A** | both agree, callee ok |
| HOOK_ACC_TICK | 0x10009668 | 0x10006584 | **0x10006370** | both agree, callee ok |
| HOOK_ACC_TAP | 0x1000847A | 0x1000597A | **0x10005766** | both agree (ldr/ldrb pair, not a BL) |
| HOOK_HX_WREG | 0x1001847E | 0x10019CB2 | **0x1001965A** | both agree, callee ok |
| HOOK_HX_RREG | 0x10017B82 | 0x1001935E | **0x10018D12** | both agree, callee ok |
| HOOK_HX_BURST | 0x10015B9C | 0x10017340 | **0x10016D1C** | both agree, callee ok |
| HOOK_HX_TICK | 0x1001C14C | 0x1001E6EC | **0x1001D670** | by hand: sole caller of mapped 0x100186D0 |
| NOP ancs_ams_start | 0x10013452 | 0x100142C2 | **0x10013F32** | 0.98 |
| NOP ancs_disc | 0x1000D068 | 0x1000D018 | **0x1000CD54** | 0.94 |
| NOP ams_disc | 0x1000CE0C | 0x1000BCB8 | **0x1000B9C8** | 0.90 |
| NOP hid_report | 0x100154BE | 0x10016BBE | **0x1001659A** | 0.92 |

## Layout
- GATT table literal 0x1002B128 (2.5.9: 0x1002C4EC). Offsets `+0x70 / -0x0B / +0x41 / +0xFA`
  = 2.5.9 (2.1.4: +0x66/-0x0B/+0x38/+0xE6). Table bytes **identical to 2.5.9** for 0x568 bytes
  → same services as the friend's SY01 2.5.9 (A00A, FF00 OTA, 0BC0, 180D, HID).
- RAM: data 0x20002000+2520, zero-init 0x200029D8+21472, used up to SP 0x20007DB8.
  Patch scratch 0x20007DC0..0x20007EBF lies above: free, as on 2.5.9.
- Image 187096 B (0x2DAD8). Stage-3 patch on 2.1.4 was ~5 KB → ends ~0x2EE90 < 0x2F000 (tight).
- Same HX3918 driver (I2C read/write/init/set-mode match at 1.00), same SC7A20 accel mode code.

## Still to check before building
- ACC_STATE idle counter field (+0x0A in 2.1.4, +0x0B in 2.5.9): read the 2.5.5 code.
- SR16 display: **done**, see re/display.md (charlieplexed 5 × 5×7 LED matrix on 14 GPIOs, framebuffer 0x20002C9C).
- Bank addresses (A0 01 diag live, or the OTA code): stride 0x31000 expected.
- verify.py stubs use 2.1.4 addresses: port them with this table.
