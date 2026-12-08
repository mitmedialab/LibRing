# SY01 stock 2.1.4: I2C, sensors, timers (static analysis, 2026-12-04)

Tags: [H] read in code, [M] medium, [G] guess.
Ghidra missed functions at 0x10016a38, 0x1001708c, 0x10018188, 0x10017560, 0x1000ef4c, 0x1000c6f8 (use fw.dis).

## I2C bus A: hardware I2C0, accelerometer [H]
- Controller table RAM 0x20002160: inst0 ctrl 0x50010000 (TX FIFO +0x10, RX FIFO +0x30); inst1 0x50010080.
- Ctrl: +0/+1 reg addr, +2 slave (addr7<<1), +3 clock div (I2C0 0x1E), +4 bit7 en / bit6 1-byte reg / bit5 start write / bit4 start read / bit3 done / bit2 NACK, +5 len-1 (≤ 32 B).
- Read `FUN_100184d8(inst, addr7, 1, reg, buf, len)`, write `FUN_100185ac(...)`: blocking, no timeout, true on ACK.
- Pins (`FUN_1001d8b8` from init `FUN_1001d090`): pin 9 mux 0x0B, pin 6 mux 0x0C ([G] 9 SCL, 6 SDA).
- GPIO: mux 0x50001060+pin, pull-up 0x50001080, dir 0x50001024 (1 = in), out 0x50001014, in 0x5000101C.
  Helpers: write `FUN_10015428(pin, v)`, read `FUN_100153fc`, mux `FUN_1001b710`, input+pull `FUN_10015284`.

## I2C bus B: bit-banged, HX3918 [H]
- SCL GPIO16, SDA GPIO18. start `FUN_10006102`, stop `FUN_1000613e`, tx byte `FUN_10006172`, rx byte `FUN_100060ba`.
- Read `FUN_10006206(0x88, reg, len, buf)`, write `FUN_10006254(0x88, reg, len, buf)`.
- HX wrappers: write reg `FUN_10018474(reg, val)`, read byte `FUN_10017b72(reg)`, burst `FUN_10015b94(reg, buf, len)`.

## SC7A20H [H]
- Addr 7-bit **0x19** (byte 0x200023C0 = 1, never written) [M-H]. Wrappers: read `FUN_10007d4c(en, reg, len, buf)`, write `FUN_10007d7c(en, reg, val)`.
- Probe `FUN_100062b0`: WHO_AM_I 0x0F == 0x11; reg 0x70 ∈ {0x11, 0x26, 0x28}. Variant byte 0x200025BD.
- Init `FUN_10008090` → `FUN_10007840(1, 8)` (also daily 00:00): 0x1F=0x40, 0x24=0xCA, 0x20=0, 0x2E=0, **0x20=0x47 (50 Hz XYZ)**, **0x23=0x98 (BDU, ±4 g, HR)**, **0x2E=0x5F (FIFO, wm 31)**, 0x21=0xB2, hidden 0x1E=5, 0x5A=7, 0x57, 0x1E=0; then `FUN_10006a64(2,1)` int, `FUN_10007b44(5,2,300)` (0x30=0x95, 0x32=5, 0x33=2).
- Power `FUN_10005f48(n)`: 1 → 0x20=0x47, 0x24=0x42, FIFO reset; 0 → 0x20=0x37 (25 Hz) or 0x27 (10 Hz). Motion via INT2_SRC 0x35 (`FUN_100066c0`).
- **Accel timer**: soft timer 0x10029C4C (struct 0x20004844), periodic **500 ms** (0x4000 ticks), cb **`FUN_10009664`**; created `FUN_1000db88`, started `FUN_100068ec`, stopped `FUN_1000632c`.
- Chain `FUN_10009664` → `FUN_10007f74` → `FUN_10008150` → `FUN_100081d8(X,Y,Z)`: FIFO_SRC 0x2F count (32 if overrun), 6 B at 0xA8 per sample.
- Raw int16 (left-justified): X 0x20006598, Y 0x200065D8, Z 0x20006618 (32 each), count 0x200025B6 (~25/call).
- Filtered copy `FUN_10007b84`: 0x2000485E/489E/48DE, count 0x200023FD.
- Pedometer `FUN_10009374(0)` (12-sample blocks), steps u32 0x20002674 → 0x20002400. Other users: sleep `FUN_10014ca0`/`FUN_10013874`, wrist-raise `FUN_1000d80c`, `FUN_1000ef94`.
- Existing realtime accel: bit2 of 0x200022CE (app cmd 0xC2) → `FUN_1000dfa8` sends 1 sample / 500 ms, 6 B BE XYZ, `FUN_10010688(buf, 6, 0xC2, 0xC, 0)`.
  Cmd handler 0x100049AC switch(cmd−0xC0); 0xC2 case 0x100049F8; 0xC3 (0x100049D4) start/stop type 7 (HR).

## HX3918 [H]
- ID reg 0x00 == 0x27 (`FUN_10015e80`, 0x28 also ok). Boot init `FUN_1001569a` (~150 writes).
- AFE `FUN_100176c8` → `FUN_10017720` (0x55=0x30, 0x57=0x2C, 0x59=0x0C, 0x5D=0x25, 0x5E=0x22, 0x5F=0x11, 0x66/0x68=8, 0x6E=0x11, 0x77=0x70, 0x90=2, 0x6A=3).
  LED/offset DAC `FUN_10015ee4`, `FUN_10018450(val, ch)` (0x60+2ch/0x61+2ch, 12 bit). Wear/LP `FUN_10017354(mode)` (0x18/0x19 = 0x1AA/0x855/0x1900; FIFO 0x3B-0x3D). LED cal `FUN_10017abc`.
- Start `FUN_1000f830(type)` (type → 0x200022B4) → `FUN_10017270(hxMode)` (mode → 0x2000246A, switch 0x100172A2), then 40 ms timer `FUN_10010d68`.
  Types: 2,5,7,8,0x11,0x12 → 0 HR; 3,4,6 → 1 **SpO2**; 1 → 2 (1 phase); 0xB,0xC → 3; 0xD,0xE → 9; 0xF,0x10 → 10.
  Init: HR `FUN_100166e0`; SpO2 `FUN_10017e38`/`FUN_10017fd0` (0x18/0x19 = 0x0500, 0x16=0x0F, 0x17=0xFF); mode 2 `FUN_10015c7c`; mode 3 `FUN_10016d0c`.
- Stop `FUN_1000f79c(type)`: save result (`FUN_10013b10` HR, `FUN_10013b74` SpO2), timer stop `FUN_10010dfc`, power down `FUN_10015f60`.
- 40 ms timer 0x100299D4 (struct 0x2000336D, 0x51F ticks), cb 0x1000ef4c: `FUN_1000cc74` each tick; every 8 ticks (5 for 0xB-0xD) `FUN_1001c144` → dispatcher 0x10017560: mode 0/10 0x100167c0, 1 0x10017f44, 2 `FUN_10018430`, 3/9 0x10016df0.
- FIFO `FUN_100178b8(u32 *dst, nPhases, signed)`: count reg 0x40, burst reg 0x41, 3 B/sample 20 bit, phase tag bits 6..5 of byte 3, sign bit 4; reset FIFO at 64 (toggle 0x3D).
  Phases: HR 2, mode 3 2, **SpO2 4**, mode 2 1. Raw out u32[] **0x20004BA4** (struct 0x20004AA0+0x104), group count byte 0x20004AA0.
- [G] rate: 0x500 period → 25.6 Hz @32.768 kHz or ~29 Hz @~37 kHz. Polled, no HX IRQ.

## Timing [H]
- HW timer base 0x50001000, 4 ch, IRQ 8+ch (+0x30 en, +0x31 clr, +0x32 mode, +0x33 status, +0x34.. compare). **32.768 kHz.** Arm `FUN_1001f448(ch, cb, ticks, mode, x)`, cbs 0x20002B18[ch]; ch1 drives soft timers.
- Soft timers: create `FUN_10010e9c(&slotPtr, periodic, cb)`, start `FUN_10010f2c(t, ticks>=5, arg)`, stop `FUN_10010fc8(t)`. ≤21 timers, array 0x20003254, state 0x20002264. Struct: +0 start, +4 expiry, +8 periodic, +0xC cb, +0x10 arg, +0x14 running, +0x15 created.
  ISR 0x1000c6f8 posts to event ring (0x1000c000, ring 0x200032A8); **callbacks run in the main loop** (`FUN_100110c4`).
- Main loop (main 0x1001ad08): `FUN_1001340c`, `FUN_10013c10`, `FUN_10011b24`, `FUN_100110c4` (timers), `FUN_100292a8` (WDT feed), `FUN_1001e9f0` (GATT tx done), `FUN_1000d4d8`, `FUN_1001dd34` (s/min tasks), `FUN_1001d0dc`, `FUN_1001dff4` (sleep: `FUN_1001a7fc` WFE 0x1001a814, deep `FUN_1001a4e0`).
- RTC 0x500010A8 IRQ2, BCD +0x14, 1 Hz; setup `FUN_1001cab0`; 1 s cb 0x10005b08.
- 20 ms hook: (A) new soft timer (655 ticks), needs 0x18 B RAM (RAM looks full); **(B) patch accel timer**: cb literal at flash **0x1000DB98** (0x10009665), period at **0x100068F0/0x100068F4** (`movs r1,#1; lsls r1,#14`); new cb calls `FUN_10009664` every 25th tick.

## Vectors
Reset 0x100000D5; NMI loop; HardFault 0x10004C51 (ROM 0x46F6 loop); IRQ0 = 0 [G BLE in ROM]; IRQ2 RTC 0x10005AE5; IRQ6/7 UART 0x10009E51/0x10009EB1; IRQ8-11 HW timer; IRQ12 GPIO 0x10004ADD (regs 0x40000010); IRQ16 ADC 0x10004A9D; IRQ22 0x10004BC9 (0x500103C0 ?); IRQ25 WDT 0x10009F39 [M]. Only GPIO10 has a callback (`FUN_1001d900`, cb 0x1002932c) [G charger/touch].

## Watchdog
Base 0x500010A0 (bit0 en, bit1 feed, bit6 clr int, bit7 int en). Init `FUN_1001e298` reload 0x2800. Feed `FUN_100292a8` each main-loop pass + LED cal loop. [G] timeout ~10 s @1 kHz or 0.31 s @32 kHz → **keep hooks short** (I2C blocks).

## Battery / charger [H]
ADC 0x50010300: select `FUN_10014fa0(0, ch)`, start `FUN_10015234`, read `FUN_10014f6c` ((+0x6C) & 0x3FF). Battery ch 3 (`FUN_1001dca4` per minute, `FUN_1001dc04` avg 5), mV = adc/1024×7200 (`FUN_1001c794`) → u16 0x200021C6; % table 0x1002991A {3050,3665,3718,3755,3785,3823,3885,3963,4051,4100,4150}. Charger ch 2 (`FUN_1001dcd0`), >300 = charging, state 0x200021B4.
Delays: `FUN_1001eea4(n)` busy loop; `FUN_10015f58` / ROM 0x6244 [G ms].
