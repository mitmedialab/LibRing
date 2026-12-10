/*
 * SY01 (PixArt PAR2860), stock RWFit firmware 30330000 2.1.4 (board PR07V21): LibRing patch.
 *
 * Port of sy01_patch03b.c (ble-re/rwfit/ in @yuxiangcheng2002's private repo)
 * (written for 30330200 2.5.9, commit fe09854), with every stock address re-resolved
 * for 2.1.4 (SY01/re/ notes, function matching of the two images). Changes:
 *   - Name "LibRing_SY01_XXX" (XXX = low 12 bits of the BLE address), like the SR08 rings.
 *   - Advertising: flags + name; scan response: version/battery manufacturer data
 *     (same format as the SR08 firmware) + the 128-bit LibRing service UUID.
 *   - No RWFit "A0" command hook (2.1.4 has a different dispatcher): the PING / flash map
 *     diagnostics go through the LibRing Control Point instead (write A0 op arg, then read).
 *   - 2.1.4 has no 0x0BC0 vendor service: the LibRing service starts at handle 0x42.
 *   - The whole patch sits below 0x2F000 (the stock image ends at 0x2AB68), so the
 *     "sector 46 / 47" split of the original is kept only as section names.
 * GATT handles and CCCD slots come from build.py (-D flags), which builds the tables.
 *
 * The code is shared with the SR16: ../../shared/pixart/patch/core.c. This file sets the SY01 stock
 * addresses and features, then includes it.
 */
#define RING_NAME_PREFIX     'L', 'i', 'b', 'R', 'i', 'n', 'g', '_', 'S', 'Y', '0', '1', '_'
#define RING_PING_CHAR       '4'
#define SR_UUID128           1   /* scan response: + the 128-bit LibRing service UUID */

#define CONN_RETRY_DROPS     50u   /* accel samples dropped before asking the host again */
#define ACC_TICKS_FAST       6554u       /* 200 ms @ 32768 Hz (~10 samples @ 50 Hz) */

/* 2.1.4 RAM and data (2.5.9 address in brackets) */
#define RAM_BLE_CONN         ((volatile uint8_t *)0x20002025u)  /* [0x2000202D] 1=connected */
#define RAM_SR_LEN           ((volatile uint8_t *)0x2000202Au)  /* [0x20002032] 0x20002020 + 0x0A */
#define RAM_REP_TBL_PTR      ((volatile uint32_t *)0x2000202Cu) /* [0x20002034] 0x20002020 + 0x0C */
#define RAM_BATT_PCT         ((volatile uint8_t *)0x200021C5u)  /* [0x200021CF] 0x1001D6D0: 0..100% */
#define RAM_BATT_MV          ((volatile uint16_t *)0x200021C6u) /* [0x200021D0] voltage in mV */
#define RAM_BATT_CHG         ((volatile uint8_t *)0x2000229Eu)  /* [0x200022A2] 0x1000E878: charging flag */
#define RAM_ACC_STATE        ((volatile uint8_t *)0x200023F0u)  /* [0x200023F8] +1: I2C addr, +0x0A: idle cnt */
#define ACC_STATE_IDLE_CNT   0x0Au                              /* [0x0B] in 2.5.9 */
#define RAM_HX3918_ID        ((volatile uint8_t *)0x2000246Bu)  /* [0x20002484] */
#define RAM_HX_MODE_CACHE    ((volatile uint8_t *)0x20002483u)  /* [0x2000249F] 0xFF = powered down */
#define RAM_PXI_CFG          ((volatile uint32_t *)0x20002518u) /* [0x20002630] +0x0C: flash layout, +0x18: gatt */
#define RAM_ACC_CTX          ((volatile uint8_t *)0x200025B4u)  /* [0x200026CC] +2: cnt, +9: var, +0x0B: mode, +0x18: decim */
#define RAM_DEV_NAME         ((volatile uint8_t *)0x20004938u)  /* [0x20004DA8] [0..15] name, [0x12] len, [0x13] or */
#define FLASH_ACC_TIMER_PP   ((void *const *)0x10029C4Cu)       /* [0x1002D05C] -> 0x20004844 */

/* 2.1.4 stock functions (2.5.9 address in brackets) */
#define STOCK_GET_BLE_ADDR   ((fn_get_addr_t)0x1001D221u)      /* [0x1001FA11] */
#define STOCK_SET_ADV_DATA   ((fn_set_adv_t)0x1001D111u)       /* [0x1001F901] */
#define STOCK_ATT_READ_RSP   ((fn_read_rsp_t)0x1001D5B5u)      /* [0x1001FDC9] */
#define STOCK_NOTIFY_SLOT    ((fn_notify_slot_t)0x100135F9u)   /* [0x10014509] */
#define STOCK_GET_MTU        ((fn_get_mtu_t)0x10019F19u)       /* [0x1001B9C9] */
#define STOCK_ATT_READ       ((fn_att_read_t)0x1000BD55u)      /* [0x1000ABB9] */
#define STOCK_ATT_WRITE      ((fn_att_write_t)0x1001E96Du)     /* [0x100217F9] */
#define STOCK_ACC_SET_MODE   ((fn_acc_set_mode_t)0x10005F49u)  /* [0x10003631] */
#define STOCK_TIMER_CREATE   ((fn_timer_create_t)0x10010E9Du)  /* [0x1001150D] */
#define STOCK_TIMER_START    ((fn_timer_start_t)0x10010F2Du)   /* [0x1001159D] */
#define STOCK_TIMER_STOP     ((fn_timer_stop_t)0x10010FC9u)    /* [0x10011639] */
#define STOCK_HX_I2C_WRITE   ((fn_hx_i2c_write_t)0x10006255u)  /* [0x1000393D] */
#define STOCK_HX_I2C_READ    ((fn_hx_i2c_read_t)0x10006207u)   /* [0x100038EF] */
#define STOCK_HX_INIT        ((fn_void_t)0x1001569Bu)          /* [0x10016E3F] */
#define STOCK_HX_SET_MODE    ((fn_u32_t)0x10017355u)           /* [0x10018B05] */
#define STOCK_DELAY_MS       ((fn_u32_t)0x1001CD9Du)           /* [0x1001F32D] */
#define STOCK_CONN_PARAM     ((fn_conn_param_t)0x1001D31Du)    /* {min, max, latency, timeout}: L2CAP update request (as FUN_1000F214) */

/* trampoline ldr literals (callees: address | 1; ASM_ACC_CTX = RAM_ACC_CTX) */
#define ASM_BOOT_CALLEE      0x1001C661
#define ASM_LOOP_CALLEE      0x1000D4D9
#define ASM_DISC_CALLEE      0x1001E129
#define ASM_CCCD_CALLEE      0x1001E8A9
#define ASM_ACC_TICK_CALLEE  0x10007F75
#define ASM_ACC_CTX          0x200025B4
#define ASM_HX_I2C_WRITE     0x10006255
#define ASM_HX_I2C_READ      0x10006207
#define ASM_HX_TICK_CALLEE   0x10017561

#include "../../shared/pixart/patch/core.c"
