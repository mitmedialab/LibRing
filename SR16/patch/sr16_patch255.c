/*
 * SR16 (PixArt PAR2860), stock RWFit firmware 30380000 2.5.5 (board SY14V10): LibRing patch.
 *
 * Port of SY01/patch/sy01_patch214.c (itself a port of the friend's 2.5.9 patch03b) to the
 * SR16 2.5.5 image: every stock address re-resolved with SR16/tools/fwmatch.py
 * (SR16/re/address_map.md; 2.5.5 is a sibling of SY01 2.5.9, same GATT table).
 *   - Name "LibRing_SR16_XXX". Diagnostics ping answers 'S' '6'.
 *   - The 0x0BC0 vendor service (0x42-0x47, CCCD slot 9) is kept: LibRing starts at 0x48.
 *   - The 5 x (5x7) LED display (SR16/re/display.md) is left to the stock code.
 *   - Comments below that say "2.1.4" describe the SY01 port; brackets = SY01 2.5.9.
 *
 * SY01 port notes (2.1.4):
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
 * Original notes follow.
 *
 * SY01 (PixArt PAR2860, 30330200-2.5.9) patch03b v2:
 *   Stage 2 LibRing Sensor & GATT Firmware — Live 50 Hz SC7A20H ACC + Single-Owner
 *   HX3918 Manual-Current / 4-Phase Raw Optical Engine + Live Battery Format 0x02
 *   over LibRing 128-bit GATT (no on-ring HR/SpO2 BPM or AGC control loop).
 *
 * Boot / OTA Recovery Safety Partitioning (Fable audit hardening):
 *   - All boot, advertising, idle main_loop, disconnect, GATT read/write/CCCD,
 *     A0 00 PING, and FF01 OTA recovery code is placed in `.text.entry` / `.text.sec46`
 *     strictly BELOW `0x2F000` (Sector 46).
 *   - Only on-demand sensor routines (invoked AFTER subscribing to ACC_CHAR or PPG_CHAR
 *     or writing a PPG register command) are linked into `.text` crossing `0x2F000`
 *     (Sector 47, strictly <= `0x30000`, leaving Sector 48 free before `0x31000` stride).
 *   - Offline Unicorn gate verifies ZERO instruction fetches >= `0x1002F000` across boot,
 *     advertising, connect, PING, BATT read, disconnect, and full FF01 OTA recovery!
 *
 * Hard boundaries:
 *   - `.text.entry` + `.text.sec46` + `.rodata*` strictly <= `0x2F000` (Sector 46)
 *   - Total image strictly <= `0x30000` (Sectors 46+47, hardware stride `0x31000`)
 *   - All mutable state strictly inside proven-free 256 B SRAM: `0x20007DC0..0x20007EBF`
 */
#include <stddef.h>
#include <stdint.h>

#define SEC46                __attribute__((section(".text.sec46")))
#define SEC46_NOINLINE       __attribute__((noinline, section(".text.sec46")))
#define SEC46_USED           __attribute__((used, noinline, section(".text.sec46")))
#define SEC47_NOINLINE       __attribute__((noinline, section(".text.sec47")))
#define SEC47_USED           __attribute__((used, noinline, section(".text.sec47")))

#define PATCH_MAGIC          0x59583342u /* 'Y','X','3','B' */

/* Features, one at a time (build.py --stage): 1 = LibRing service, name, battery, diagnostics;
 * 2 = + 50 Hz accelerometer stream; 3 = + PPG (HX3918). build.py hooks only what a stage uses. */
#ifndef PATCH_STAGE
#define PATCH_STAGE 3
#endif
#define STATE_ADDR           0x20007DC0u

#define ACC_SLOTS            12u
#define CONN_RETRY_DROPS     15u   /* accel samples dropped before asking the host again (SR16: 15,
                                    * 50 left Chrome on Linux slow ~5 s at the stream start) */
#define CMD_SLOTS            9u
#define ACC_TICKS_500MS      16384u      /* stock 500 ms @ 32768 Hz */
#define ACC_TICKS_FAST       655u        /* 20 ms @ 32768 Hz: ~1 sample per FIFO read, evenly spaced like
                                            * the SR08, with a 40 ms hole ~2/s (timer vs sensor clock).
                                            * 200 ms: bursts of 10 (jerky apps). 15 / 10 ms: the stock tick
                                            * work starves the main loop, the stream stops (live 2026-12-08) */
#define PPG_TICKS_100MS      3277u       /* 100 ms @ 32768 Hz (matches LibRing poll) */
#define HX_I2C_ADDR8         0x88u

/* cleanup_req latch bits (executed unconditionally even if host re-subscribes immediately) */
#define CLEANUP_PPG          0x01u
#define CLEANUP_ACC          0x02u

/* LibRing GATT handles & report table slots: from build.py (-D), which builds the tables */
#ifndef SLOT_LIBRING_ACC
#error "build with build.py (GATT handles and slots come from the table builder)"
#endif

/* Short 16-bit IDs extracted by PAR2860 0x1B370 from 128-bit UUID bytes [12..13] */
#define UUID16_CTRL_POINT    0x686Au
#define UUID16_ACC_CHAR      0x9165u
#define UUID16_BTN_CHAR      0x553Du
#define UUID16_BATT_CHAR     0x75C3u
#define UUID16_PPG_CHAR      0x0718u

/* Stock 2.1.4 RAM locations (2.5.9 address in brackets) */
typedef void (*fn_flash_read_t)(uint32_t addr, uint32_t len, void *buf);
#define ROM_FLASH_READ       ((fn_flash_read_t)0x5359u)  /* ROM, physical address (SY01 notes) */
#define RAM_BLE_CONN         ((volatile uint8_t *)0x2000202Du)  /* [0x2000202D] 1=connected */
#define RAM_SR_LEN           ((volatile uint8_t *)0x20002032u)  /* [0x20002032] 0x20002020 + 0x0A */
#define RAM_REP_TBL_PTR      ((volatile uint32_t *)0x20002034u) /* [0x20002034] 0x20002020 + 0x0C */
#define RAM_BATT_PCT         ((volatile uint8_t *)0x200021CFu)  /* [0x200021CF] 0x1001D6D0: 0..100% */
#define RAM_BATT_MV          ((volatile uint16_t *)0x200021D0u) /* [0x200021D0] voltage in mV */
#define RAM_BATT_CHG         ((volatile uint8_t *)0x200022D4u)  /* charge state: 0 off the charger, 1-2 plugged (charger task 0x1001F740; was 0x200022E2 = screen on, wrong) */
#define RAM_ACC_STATE        ((volatile uint8_t *)0x20002430u)  /* [0x200023F8] +1: I2C addr, +0x0A: idle cnt */
#define ACC_STATE_IDLE_CNT   0x0Bu                              /* [0x0B] in 2.5.9 */
#define RAM_HX3918_ID        ((volatile uint8_t *)0x200024BBu)  /* [0x20002484] */
#define RAM_HX_MODE_CACHE    ((volatile uint8_t *)0x200024D7u)  /* [0x2000249F] 0xFF = powered down */
#define RAM_PXI_CFG          ((volatile uint32_t *)0x20002544u) /* [0x20002630] +0x0C: flash layout, +0x18: gatt */
#define RAM_ACC_CTX          ((volatile uint8_t *)0x200025E0u)  /* [0x200026CC] +2: cnt, +9: var, +0x0B: mode, +0x18: decim */
#define RAM_DEV_NAME         ((volatile uint8_t *)0x20004EF2u)  /* [0x20004DA8] [0..15] name, [0x12] len, [0x13] or */
#define FLASH_ACC_TIMER_PP   ((void *const *)0x1002C838u)       /* [0x1002D05C] -> 0x20004844 */

typedef void     (*fn_get_addr_t)(uint8_t *out7);
typedef uint32_t (*fn_set_adv_t)(const uint8_t *adv, uint32_t adv_len, const uint8_t *sr, uint32_t sr_len);
typedef void     (*fn_read_rsp_t)(uint32_t len, const uint8_t *buf);
typedef uint32_t (*fn_notify_slot_t)(uint32_t slot, uint32_t len, const uint8_t *buf);
typedef uint16_t (*fn_get_mtu_t)(void);
typedef void     (*fn_att_read_t)(uint32_t r0, uint32_t r1);
typedef void     (*fn_att_write_t)(uint32_t uuid16, uint32_t len, const uint8_t *data);
typedef void     (*fn_acc_set_mode_t)(uint32_t mode);
typedef uint32_t (*fn_timer_create_t)(void **pp_timer, uint32_t repeated, void (*cb)(void *));
typedef uint32_t (*fn_timer_start_t)(void *p_timer, uint32_t ticks, void *ctx);
typedef uint32_t (*fn_timer_stop_t)(void *p_timer);
typedef void     (*fn_hx_i2c_write_t)(uint32_t dev8, uint32_t reg, uint32_t len, const uint8_t *buf);
typedef void     (*fn_hx_i2c_read_t)(uint32_t dev8, uint32_t reg, uint32_t len, uint8_t *buf);
typedef void     (*fn_void_t)(void);
typedef void     (*fn_conn_param_t)(const uint16_t *min_max_lat_to);
typedef uint32_t (*fn_gpio_read_t)(uint32_t pin);
typedef void     (*fn_u32_t)(uint32_t);
typedef uint32_t (*fn_ret_u32_t)(void);

#define STOCK_GET_BLE_ADDR   ((fn_get_addr_t)0x1001E8FDu)      /* [0x1001FA11] */
#define STOCK_SET_ADV_DATA   ((fn_set_adv_t)0x1001E7EDu)       /* [0x1001F901] */
#define STOCK_ATT_READ_RSP   ((fn_read_rsp_t)0x1001ECB5u)      /* [0x1001FDC9] */
#define STOCK_NOTIFY_SLOT    ((fn_notify_slot_t)0x1001416Du)   /* [0x10014509] */
#define STOCK_GET_MTU        ((fn_get_mtu_t)0x1001B35Du)       /* [0x1001B9C9] */
#define STOCK_ATT_READ       ((fn_att_read_t)0x1000A8C5u)      /* [0x1000ABB9] */
#define STOCK_ATT_WRITE      ((fn_att_write_t)0x100204E5u)     /* [0x100217F9] */
#define STOCK_ACC_SET_MODE   ((fn_acc_set_mode_t)0x10003499u)  /* [0x10003631] */
#define STOCK_TIMER_CREATE   ((fn_timer_create_t)0x10011251u)  /* [0x1001150D] */
#define STOCK_TIMER_START    ((fn_timer_start_t)0x100112E1u)   /* [0x1001159D] */
#define STOCK_TIMER_STOP     ((fn_timer_stop_t)0x1001137Du)    /* [0x10011639] */
#define STOCK_HX_I2C_WRITE   ((fn_hx_i2c_write_t)0x100037A5u)  /* [0x1000393D] */
#define STOCK_HX_I2C_READ    ((fn_hx_i2c_read_t)0x10003757u)   /* [0x100038EF] */
#define STOCK_HX_INIT        ((fn_void_t)0x1001681Bu)          /* [0x10016E3F] */
#define STOCK_HX_SET_MODE    ((fn_u32_t)0x100184B9u)           /* [0x10018B05] */
#define STOCK_DELAY_MS       ((fn_u32_t)0x1001E275u)           /* [0x1001F32D] */
#define STOCK_GPIO_READ      ((fn_gpio_read_t)0x100164D9u)     /* (pin) -> 0/1, input register (SR16) */
#define BTN_GPIO             10u                               /* touch button: GPIO 10 IRQ cb 0x1002AFF4 */
#define STOCK_TOUCH_IRQ_CB   ((fn_void_t)0x1002AFF5u)          /* GPIO 10 callback: starts the touch poll */
#define SIM_TOUCH_ON         0x80u
#define SIM_TOUCH_IRQ        0x40u
#define STOCK_CHARGER_DETECT ((fn_ret_u32_t)0x1001F6DDu)      /* charger ADC: 0 none, 1/2 plugged */
#define STOCK_CONN_PARAM     ((fn_conn_param_t)0x1001EA1Du)    /* {min, max, latency, timeout}: L2CAP update request (as FUN_1000F214) */

typedef struct __attribute__((packed)) {
    int16_t x;
    int16_t y;
    int16_t z;
} acc_sample_t;

typedef struct {
    uint32_t magic;              /* +0x00 (4) */
    uint8_t  opt_owned;          /* +0x04 (1) -- FIXED OFFSET +4 for ASM gate trampolines */
    uint8_t  ppg_want;           /* +0x05 (1) 1 when PPG CCCD subscribed */
    uint8_t  ppg_active;         /* +0x06 (1) 1 when PPG timer running */
    uint8_t  ppg_mode;           /* +0x07 (1) 0=HR, 1=SpO2 */
    uint8_t  led_off_mask;       /* +0x08 (1) urgent LED-off bypass bits 0..5=0x26..0x2B, bit6=0xFB 0 */
    uint8_t  led_sel;            /* +0x09 (1) high nibble LED code (0x00/0x10/0x20/0x40) */
    uint8_t  fifo_first_read;    /* +0x0A (1) drop first FIFO word after reset */
    uint8_t  ppg_poll_due;       /* +0x0B (1) set by 100 ms timer CB, cleared on main loop */
    uint8_t  ppg_timer_created;  /* +0x0C (1) */
    uint8_t  ppg_timer_running;  /* +0x0D (1) */
    uint8_t  ppg_seq;            /* +0x0E (1) LibRing PPG packet seq */
    uint8_t  ppg_tx_len;         /* +0x0F (1) 0=idle, >0=pending notify len in ppg_pkt */
    uint8_t  reg18_per_l;        /* +0x10 (1) tracked HX3918 reg 0x18 (period low) */
    uint8_t  reg19_per_h;        /* +0x11 (1) tracked HX3918 reg 0x19 (period high) */
    uint8_t  reg28_cur;          /* +0x12 (1) tracked HX3918 reg 0x28 (phase 2 current) */
    uint8_t  acc_want;           /* +0x13 (1) 1 when ACC CCCD subscribed */
    uint8_t  acc_streaming;      /* +0x14 (1) 1 when 50 Hz tap active */
    uint8_t  acc_hw_fast;        /* +0x15 (1) 0=500ms stock, 1=20ms fast, 2=pending 500ms recovery */
    uint8_t  acc_head;           /* +0x16 (1) 0..ACC_SLOTS-1 */
    uint8_t  acc_tail;           /* +0x17 (1) 0..ACC_SLOTS-1 */
    uint8_t  acc_count;          /* +0x18 (1) 0..ACC_SLOTS */
    uint8_t  acc_drops;          /* +0x19 (1) sat8 BLE ring drops */
    uint8_t  cmd_head;           /* +0x1A (1) 0..CMD_SLOTS-1 */
    uint8_t  cmd_tail;           /* +0x1B (1) 0..CMD_SLOTS-1 */
    uint8_t  cmd_count;          /* +0x1C (1) 0..CMD_SLOTS */
    uint8_t  tx_turn;            /* +0x1D (1) fairness toggle PPG vs ACC */
    uint8_t  cleanup_req;        /* +0x1E (1) CLEANUP_PPG | CLEANUP_ACC unconditional latches */
    uint8_t  adv_built;          /* +0x1F (1) ADV build count */
    uint8_t  ble_mac[6];         /* +0x20 (6) addr7[1..6] */
    uint8_t  last_w[2];          /* +0x26 (2) last ACCEPTED PPG/CTRL write for GATT readback */
    uint16_t ppg_sent;           /* +0x28 (2) delivered PPG packets */
    uint16_t acc_sent;           /* +0x2A (2) delivered ACC notifications */
    uint8_t  opt_timer_node[26]; /* +0x2C (26) -> 0x46 (stock timer: fields up to +0x19, SR16 0x10011250) */
    uint8_t  btn_last;           /* +0x46 (1)  touch button level last notified (GPIO 10, 1 = touched) */
    uint8_t  sim_touch;          /* +0x47 (1)  simulated touch (Control Point A1): bit7 on, bit6 IRQ due,
                                  *  bit0 level; 0 = the real pin */
    uint8_t  cmd_q[CMD_SLOTS][2];/* +0x48 (18) -> 0x5A (pure 2-byte write FIFO, never TX-blocked) */
    uint8_t  conn_fast;          /* +0x5A (1)  bits 1:0 interval requested while streaming (0 none,
                                  *  1 = 7.5-10 ms, 2 = 15-30 ms Apple-safe), bits 7:2 re-requests (sat) */
    uint8_t  conn_press;         /* +0x5B (1)  accel samples dropped since the last request (sat) */
    uint8_t  diag_op;            /* +0x5C (1)  last Control Point "A0 op arg" diagnostics request */
    uint8_t  diag_arg;           /* +0x5D (1) */
    uint8_t  fe_start;           /* +0x5E (1)  pending [0xFE, start, count] start reg */
    uint8_t  fe_count;           /* +0x5F (1)  pending [0xFE, start, count] count (0=none, 1..16) */
    acc_sample_t acc_ring[ACC_SLOTS]; /* +0x60 (72) -> 0xA8 (12 x 6 B samples) */
    uint8_t  ppg_pkt[84];        /* +0xA8 (84) -> 0xFC (reusable <=83 B PPG/FE notify buf) */
    uint8_t  acc_overrun;        /* +0xFC (1) sat8 sensor FIFO overrun */
    uint8_t  ppg_drops;          /* +0xFD (1) sat8 PPG bus/MTU/overflow count */
    uint8_t  cmd_drops;          /* +0xFE (1) sat8 rejected cmd_q overflow count */
    uint8_t  last_variant;       /* +0xFF (1) SC7A20 variant (2=SC7A20H) */
} patch03b_state_t;

_Static_assert(offsetof(patch03b_state_t, opt_owned) == 4u, "opt_owned must stay at offset 4");
_Static_assert(offsetof(patch03b_state_t, cmd_q) == 0x48u, "cmd_q must stay at offset 0x48");
_Static_assert(sizeof(patch03b_state_t) == 256u, "patch03b_state_t must be 256 bytes");

/* Forward declarations for Sector 47 on-demand sensor routines */
void patch_ppg_on_timer(void *ctx);
static void sensor_step_active_main(patch03b_state_t *st);
static void restore_acc_timer_main(patch03b_state_t *st);
static uint8_t enter_acc_50hz_main(patch03b_state_t *st);
static void release_hx_main(patch03b_state_t *st);
static void diag_reply(patch03b_state_t *st, uint8_t *out_buf);
static void bulk_reply(patch03b_state_t *st);
void sys_reset(void);

/* stage 4 app state, raw view for the always-on accel hooks (struct app_state_t further down) */
#define APP_ADDR             0x20007EC0u
#define APP_MAGIC            0x41505031u /* 'APP1' */
#define APP_OFF_CLOSING      10u
#define APP_OFF_ACC          104u
#define APP_OFF_ACC_N        110u
static inline __attribute__((always_inline)) uint32_t app_wants_acc(void) {
    return PATCH_STAGE >= 4 && *(volatile uint32_t *)APP_ADDR == APP_MAGIC
           && *(volatile uint8_t *)(APP_ADDR + APP_OFF_CLOSING) == 0u;
}
#if PATCH_STAGE >= 4
static void app_set(uint32_t on);
static void app_main_step(void);
#else
static inline void app_set(uint32_t on);
static inline void app_main_step(void);
#endif
static inline patch03b_state_t *get_state(void) {
    return (patch03b_state_t *)STATE_ADDR;
}

static inline uint32_t irq_lock(void) {
    uint32_t pm;
    __asm__ volatile("mrs %0, primask\ncpsid i\n" : "=r"(pm) :: "memory");
    return pm;
}

static inline void irq_unlock(uint32_t pm) {
    __asm__ volatile("msr primask, %0\n" :: "r"(pm) : "memory");
}

/* ==================== SECTOR 46 CORE (BOOT / ADV / GATT / IDLE / OTA / PING) ==================== */

SEC46_NOINLINE
static void mem_zero(uint8_t *dst, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) {
        dst[i] = 0u;
    }
}

SEC46
static void sat_inc8(uint8_t *p) {
    if (*p < 0xFFu) {
        (*p)++;
    }
}

SEC46
static uint8_t hex_nibble(uint8_t v) {
    v &= 0x0Fu;
    return (uint8_t)(v < 10u ? ('0' + v) : ('A' + (v - 10u)));
}

SEC46
static void read_bytes_safe(uint32_t addr, uint8_t *dst, uint32_t n) {
    const volatile uint8_t *src = (const volatile uint8_t *)addr;
    for (uint32_t i = 0u; i < n; i++) {
        dst[i] = src[i];
    }
}

SEC46_NOINLINE
static void ensure_init(patch03b_state_t *st) {
    if (st->magic != PATCH_MAGIC) {
        mem_zero((uint8_t *)st, sizeof(*st));
        st->magic = PATCH_MAGIC;
        st->reg18_per_l = 0x00u;
        st->reg19_per_h = 0x05u; /* 0x0500 = 1280 -> 25.00 Hz default */
    }
}

SEC46_NOINLINE
static uint16_t read_rep_cccd(uint32_t slot) {
    uint32_t base = *RAM_REP_TBL_PTR;
    if (base == 0u || slot >= 20u) {
        return 0u;
    }
    const volatile uint8_t *e = (const volatile uint8_t *)(base + 1u + slot * 10u);
    return (uint16_t)((uint16_t)e[8] | ((uint16_t)e[9] << 8));
}

SEC46
static void clear_libring_cccds(void) {
    uint32_t base = *RAM_REP_TBL_PTR;
    if (base == 0u) {
        return;
    }
    for (uint32_t slot = SLOT_LIBRING_ACC; slot <= SLOT_LIBRING_PPG; slot++) {
        volatile uint8_t *e = (volatile uint8_t *)(base + 1u + slot * 10u);
        e[8] = 0u;
        e[9] = 0u;
    }
}

/* Live SY01 battery mapped to LibRing Format 0x02 reading (323 == 4150 mV). */
SEC46_NOINLINE
static void read_batt_info(uint16_t *out_reading, uint8_t *out_pct, uint8_t *out_chg) {
    uint16_t mv = *RAM_BATT_MV;
    uint8_t pct = *RAM_BATT_PCT;
    if (pct > 100u) {
        pct = 100u;
    }
    uint8_t chg = (*RAM_BATT_CHG != 0u) ? 1u : 0u;
    uint16_t reading = 0u;
    if (mv >= 2500u && mv <= 5000u) {
        /* 5101 / 65536 = 0.077835 ~= 323 / 4150 = 0.077831 (zero __aeabi_uidiv) */
        reading = (uint16_t)(((uint32_t)mv * 5101u) >> 16);
    }
    *out_reading = reading;
    *out_pct = pct;
    *out_chg = chg;
}

/* Unconditionally execute latched hardware teardowns (even if host re-subscribed!) */
SEC46_NOINLINE
static void process_cleanup_main(patch03b_state_t *st) {
    uint32_t pm = irq_lock();
    uint8_t req = st->cleanup_req;
    st->cleanup_req = 0u;
    if (req & CLEANUP_ACC) {
        st->acc_streaming = 0u;
        st->acc_head = 0u;
        st->acc_tail = 0u;
        st->acc_count = 0u;
    }
    if (req & CLEANUP_PPG) {
        st->ppg_active = 0u;
        st->ppg_poll_due = 0u;
        st->ppg_tx_len = 0u;
    }
    irq_unlock(pm);

    if (req & CLEANUP_PPG) {
        if (st->opt_owned || st->ppg_timer_running) {
            release_hx_main(st);
        }
    }
    if (req & CLEANUP_ACC) {
        if (st->acc_hw_fast != 0u) {
            restore_acc_timer_main(st);
        }
    }
}

SEC46_USED
void patch_boot_init(void) {
    patch03b_state_t *st = get_state();
    mem_zero((uint8_t *)st, sizeof(*st));
    st->magic = PATCH_MAGIC;
    st->reg18_per_l = 0x00u;
    st->reg19_per_h = 0x05u;
    app_set(2u);   /* stage 4: never resume the app after a reset (RAM survives a crash) */
}

SEC46_USED
void patch_on_disconnect(void) {
    patch03b_state_t *st = get_state();
    uint32_t pm = irq_lock();
    ensure_init(st);
    st->acc_want = 0u;
    st->acc_streaming = 0u;
    st->acc_head = 0u;
    st->acc_tail = 0u;
    st->acc_count = 0u;
    st->ppg_want = 0u;
    st->ppg_active = 0u;
    st->ppg_poll_due = 0u;
    st->ppg_tx_len = 0u;
    st->cmd_head = 0u;
    st->cmd_tail = 0u;
    st->cmd_count = 0u;
    st->fe_count = 0u;
    st->led_off_mask = 0u;
    st->conn_fast = 0u;
    st->conn_press = 0u;
    st->sim_touch = 0u;   /* back to the real touch pin */
    if (st->opt_owned || st->ppg_timer_running) {
        st->cleanup_req |= CLEANUP_PPG;
    }
    if (st->acc_hw_fast != 0u) {
        st->cleanup_req |= CLEANUP_ACC;
    }
    clear_libring_cccds();
    irq_unlock(pm);
}

/* HOOK_CCCD (CCCD write, GAP callback): flag-only, ZERO I2C/timer calls */
SEC46_USED
void patch_on_cccd_write(uint32_t handle, uint32_t val) {
    patch03b_state_t *st = get_state();
    uint32_t pm = irq_lock();
    ensure_init(st);
    uint8_t en = (val & 1u) ? 1u : 0u;
    if ((uint16_t)handle == HDL_ACC_CCCD && PATCH_STAGE >= 2) {
        st->acc_want = en;
        if (!en) {
            st->acc_streaming = 0u;
            st->acc_head = 0u;
            st->acc_tail = 0u;
            st->acc_count = 0u;
            if (st->acc_hw_fast != 0u) {
                st->cleanup_req |= CLEANUP_ACC;
            }
        }
    } else if ((uint16_t)handle == HDL_PPG_CCCD && PATCH_STAGE >= 3) {
        st->ppg_want = en;
        if (!en) {
            st->ppg_active = 0u;
            st->ppg_poll_due = 0u;
            st->ppg_tx_len = 0u;
            st->cmd_head = 0u;
            st->cmd_tail = 0u;
            st->cmd_count = 0u;
            st->fe_count = 0u;
            st->led_off_mask = 0u;
            if (st->opt_owned || st->ppg_timer_running) {
                st->cleanup_req |= CLEANUP_PPG;
            }
        }
    }
    irq_unlock(pm);
}

/* HOOK_ADV_SET: "LibRing_SY01_XXX" advertising, scan response = LibRing manufacturer data
 * (same format as the SR08 firmware: version, flags, battery reading - 200, %) + 128-bit UUID */
#ifndef PATCH_ADV_PASSTHRU
#define PATCH_ADV_PASSTHRU 0u  /* debug variant 1: stock advertising data, only counted */
#endif
#ifndef PATCH_RAM_NAME
#define PATCH_RAM_NAME 1u  /* debug variant 0: leave the stock RAM name (GAP 0x2A00, flash copy) alone */
#endif
#ifndef PATCH_VERSION
#define PATCH_VERSION 0u   /* 4 bytes, big-endian in the advertising: from build.py (git commit) */
#endif
#ifndef PATCH_FLAGS
#define PATCH_FLAGS 0u     /* bit 0: modified (uncommitted) */
#endif

/* Builds the advertising + scan response in the stock buffers (SR16: adv 0x20002043, 31 B;
 * scan response 0x20002062, only 26 B: a stock struct starts at 0x2000207C) */
SEC46_USED
void patch_adv_set(uint8_t *adv_buf, uint8_t *sr_buf) {
    static const uint8_t k_prefix[13] = {'L', 'i', 'b', 'R', 'i', 'n', 'g', '_', 'S', 'R', '1', '6', '_'};

    patch03b_state_t *st = get_state();
    ensure_init(st);

    uint8_t addr7[7];
    mem_zero(addr7, sizeof(addr7));
    STOCK_GET_BLE_ADDR(addr7);
    for (uint32_t i = 0u; i < 6u; i++) {
        st->ble_mac[i] = addr7[1u + i];   /* little-endian: [0] = lowest byte */
    }

    /* XXX = low 12 bits of the address: 30:33:00:00:20:F3 -> "0F3" */
    uint8_t name[16];
    for (uint32_t i = 0u; i < 13u; i++) {
        name[i] = k_prefix[i];
    }
    name[13] = hex_nibble(addr7[2]);
    name[14] = hex_nibble((uint8_t)(addr7[1] >> 4));
    name[15] = hex_nibble(addr7[1]);

#if PATCH_RAM_NAME
    uint8_t or_sum = 0u;
    for (uint32_t i = 0u; i < 16u; i++) {
        RAM_DEV_NAME[i] = name[i];
        or_sum |= name[i];
    }
    RAM_DEV_NAME[0x12] = 16u;
    RAM_DEV_NAME[0x13] = or_sum;
#endif

    uint16_t reading = 0u;
    uint8_t pct = 0u;
    uint8_t chg = 0u;
    read_batt_info(&reading, &pct, &chg);
    uint8_t batt_raw = 0u;
    if (reading > 200u) {
        uint16_t diff = (uint16_t)(reading - 200u);
        batt_raw = (diff > 255u) ? 255u : (uint8_t)diff;
    }
    /* bits 3-4 = 3: the % comes from the ring's own battery table (no learning) */
    uint8_t flags = (uint8_t)(PATCH_FLAGS | 0x18u | (chg ? 0x04u : 0x00u));

    /* Advertising (21 / 31 B): Flags (3) + Complete Name (18) */
    uint32_t p = 0u;
    adv_buf[p++] = 2u;
    adv_buf[p++] = 0x01u;
    adv_buf[p++] = 0x06u;
    adv_buf[p++] = 17u;
    adv_buf[p++] = 0x09u;
    for (uint32_t i = 0u; i < 16u; i++) {
        adv_buf[p++] = name[i];
    }

    /* Scan response (11 / 26 B): 0xFFFF manufacturer data. No 128-bit service UUID (SY01 has
     * it): 29 B overwrote 3 bytes of the stock struct at 0x2000207C and broke the button/UI.
     * Apps find the rings by name. */
    uint32_t q = 0u;
    sr_buf[q++] = 10u;
    sr_buf[q++] = 0xFFu;
    sr_buf[q++] = 0xFFu;
    sr_buf[q++] = 0xFFu;
    sr_buf[q++] = (uint8_t)(PATCH_VERSION >> 24);
    sr_buf[q++] = (uint8_t)(PATCH_VERSION >> 16);
    sr_buf[q++] = (uint8_t)(PATCH_VERSION >> 8);
    sr_buf[q++] = (uint8_t)PATCH_VERSION;
    sr_buf[q++] = flags;
    sr_buf[q++] = batt_raw;
    sr_buf[q++] = pct;
    *RAM_SR_LEN = (uint8_t)q;
    st->adv_built++;

    (void)STOCK_SET_ADV_DATA(adv_buf, p, sr_buf, q);
}

/* Debug variant (PATCH_ADV_PASSTHRU): stock advertising data, only counted */
SEC46_USED
uint32_t patch_adv_passthru(uint8_t *adv_buf, uint32_t adv_len, uint8_t *sr_buf, uint32_t sr_len) {
    patch03b_state_t *st = get_state();
    ensure_init(st);
    st->adv_built++;
    return STOCK_SET_ADV_DATA(adv_buf, adv_len, sr_buf, sr_len);
}

/* HOOK_TOUCH_READ (stage 2+): the stock touch code reads GPIO 10 at 2 places (IRQ callback
 * 0x1002AFF8, touch poll 0x1001976C, 1 = touched). A simulated touch (Control Point
 * [A1, level, 0], for camera tests from the PC) replaces the pin level. Runs in IRQ/timer context. */
SEC46_USED
uint32_t patch_touch_read(uint32_t pin) {
    patch03b_state_t *st = get_state();
    if (st->magic == PATCH_MAGIC && pin == BTN_GPIO && (st->sim_touch & SIM_TOUCH_ON) != 0u) {
        return st->sim_touch & 1u;
    }
    return STOCK_GPIO_READ(pin);
}

/* HOOK_CHARGER (stage 2+): the 6 calls of the stock charger detector 0x1001F6DC (0 none, 1/2 plugged).
 * While a simulated touch is in use (camera tests) it says "no charger": the stock unplug handling
 * runs and the full UI works on the charger (stock: charge page only, redrawn every tick by the charger
 * task 0x1000DB78). The charger chip still charges. Real state again on [A1 FF 00] or a disconnection. */
SEC46_USED
uint32_t patch_charger(void) {
    patch03b_state_t *st = get_state();
    if (st->magic == PATCH_MAGIC && (st->sim_touch & SIM_TOUCH_ON) != 0u) {
        return 0u;
    }
    return STOCK_CHARGER_DETECT();
}

/* HOOK_CONN_SLOW (stage 2+): the stock firmware asks for a slow connection interval once per
 * connection (event 0x8000 -> 187.5 ms, 0x1000ACA4; 0x1000F200 -> 125/187.5 ms). 187.5 ms
 * allows ~5 notifications/s: while a sensor streams, skip it (live 2026-12-08: 5 s at ~5/s,
 * ~5 s after each connection, until CONN_RETRY_DROPS re-requested a fast interval). */
SEC46_USED
void patch_conn_gate(const uint16_t *p) {
    patch03b_state_t *st = get_state();
    ensure_init(st);
    if (st->acc_streaming || st->ppg_active) {
        return;
    }
    STOCK_CONN_PARAM(p);
}

/* HOOK_ATT_READ: LibRing dynamic reads (CCCDs, ACC, BTN, BATT Format 0x02, PPG) */
SEC46_USED
void patch_att_read(uint32_t r0, uint32_t r1) {
    uint16_t chr_uuid = (uint16_t)(r0 >> 16);
    uint16_t hdl = (uint16_t)(r1 & 0xFFFFu);
    patch03b_state_t *st = get_state();
    ensure_init(st);

    uint8_t buf[8];
    uint32_t slot = 0xFFu;
    if (hdl == HDL_ACC_CCCD) {
        slot = SLOT_LIBRING_ACC;
    } else if (hdl == HDL_BTN_CCCD) {
        slot = SLOT_LIBRING_BTN;
    } else if (hdl == HDL_BATT_CCCD) {
        slot = SLOT_LIBRING_BATT;
    } else if (hdl == HDL_PPG_CCCD) {
        slot = SLOT_LIBRING_PPG;
    }

    if (slot != 0xFFu) {
        uint16_t v = read_rep_cccd(slot);
        buf[0] = (uint8_t)(v & 0xFFu);
        buf[1] = (uint8_t)(v >> 8);
        STOCK_ATT_READ_RSP(2u, buf);
        return;
    }

    if (chr_uuid == UUID16_CTRL_POINT) {
        if (st->diag_op & 0x80u) {          /* after [A4, a, b]: a memory block */
            bulk_reply(st);
            return;
        }
        diag_reply(st, buf);
        STOCK_ATT_READ_RSP(8u, buf);
        return;
    }
    if (chr_uuid == UUID16_ACC_CHAR) {
        mem_zero(buf, 8u);
        buf[6] = 3u;    /* +-16 g */
        buf[7] = 127u;  /* unknown RSSI */
        STOCK_ATT_READ_RSP(8u, buf);
        return;
    }
    if (chr_uuid == UUID16_BTN_CHAR) {
        buf[0] = (uint8_t)patch_touch_read(BTN_GPIO);
        STOCK_ATT_READ_RSP(1u, buf);
        return;
    }
    if (chr_uuid == UUID16_BATT_CHAR) {
        uint16_t reading = 0u;
        uint8_t pct = 0u;
        uint8_t chg = 0u;
        read_batt_info(&reading, &pct, &chg);
        /* libring.battery_mv treats charge_offset_fw==0 as falsy and falls back to 20;
         * use charge_offset_fw=1 and pre-compensate reading by +1 while charging. */
        if (chg && reading > 0u) {
            reading++;
        }
        buf[0] = (uint8_t)(reading >> 8);
        buf[1] = (uint8_t)(reading & 0xFFu);
        buf[2] = chg;
        buf[3] = 0x02u; /* LibRing Format 0x02 */
        buf[4] = pct;
        buf[5] = 123u;  /* 323 - 200 */
        buf[6] = 1u;    /* charge offset = 1 (truthy in libring.py) */
        buf[7] = 0x03u; /* fixed calibration scale */
        STOCK_ATT_READ_RSP(8u, buf);
        return;
    }
    if (chr_uuid == UUID16_PPG_CHAR) {
        buf[0] = st->last_w[0];
        buf[1] = st->last_w[1];
        STOCK_ATT_READ_RSP(2u, buf);
        return;
    }

    STOCK_ATT_READ(r0, r1);
}

/*
 * HOOK_ATT_WRITE: enqueue LibRing CTRL_POINT / PPG_CHAR writes (ZERO I2C in CB!).
 * Safety guarantees:
 *   - 3-byte [0xFE, start, count] readbacks live in a dedicated slot (fe_start/fe_count),
 *     completely decoupled from cmd_q so BLE TX congestion NEVER blocks register writes.
 *   - Rejected writes (queue full, non-LED-off; or duplicate 0xFE while one is pending)
 *     increment cmd_drops and NEVER overwrite last_w.
 *   - Safety LED-off writes (0x26..0x2B = 0 or 0xFB = 0) NEVER drop even on full queue:
 *     they latch into led_off_mask AND neutralize any earlier queued writes to those LED
 *     registers in cmd_q so stale writes can never re-light the LED.
 */
SEC46_USED
void patch_att_write(uint32_t uuid16, uint32_t len, const uint8_t *data) {
    patch03b_state_t *st = get_state();
    ensure_init(st);

    if (uuid16 == UUID16_CTRL_POINT || uuid16 == UUID16_PPG_CHAR) {
        if (data == NULL || len < 2u || len > 3u) {
            return;
        }
        if (uuid16 == UUID16_CTRL_POINT && len == 3u && data[0] == 0xA1u) {
            /* simulated touch: [A1, 1, 0] touch, [A1, 0, 0] release, [A1, FF, 0] real pin again */
            uint8_t lvl = data[1];
            uint8_t v = 0u;
            if (lvl != 0xFFu) {
                v = (uint8_t)(SIM_TOUCH_ON | (lvl ? 1u : 0u));
                if (lvl && (st->sim_touch & 1u) == 0u) {
                    v |= SIM_TOUCH_IRQ;      /* rising edge: the main loop runs the IRQ callback */
                }
            }
            st->sim_touch = v;
            return;
        }
        if (uuid16 == UUID16_CTRL_POINT && len == 3u && data[0] == 0xA2u && PATCH_STAGE >= 4) {
            app_set(data[1] == 1u);   /* stage 4: [A2, 1, 0] app owns the screen, [A2, 0, 0] stock UI */
            return;
        }
        if (uuid16 == UUID16_CTRL_POINT && len == 3u && data[0] == 0xA4u) {
            /* bulk read request (read-only): the next Control Point read returns the block */
            st->diag_op = (uint8_t)(0x80u | (data[1] & 0x7Fu));
            st->diag_arg = data[2];
            return;
        }
        if (uuid16 == UUID16_CTRL_POINT && len == 3u && data[0] == 0xA0u) {
            /* diagnostics request, answered by the next Control Point read */
            st->diag_op = data[1];
            st->diag_arg = data[2];
            return;
        }
        if (PATCH_STAGE < 3) {
            return;   /* no HX3918 register access before stage 3 */
        }
        uint8_t b0 = data[0];
        uint8_t b1 = data[1];
        if (len == 3u) {
            /* Match user_proxr.c:639 strictly: [0xFE, start, count] with 1 <= count <= 16 */
            if (b0 != 0xFEu || data[2] == 0u || data[2] > 16u) {
                return;
            }
            uint32_t pm = irq_lock();
            if (st->fe_count == 0u) {
                st->fe_start = b1;
                st->fe_count = data[2];
                st->last_w[0] = b0;
                st->last_w[1] = b1;
            } else {
                sat_inc8(&st->cmd_drops);
            }
            irq_unlock(pm);
            return;
        }
        if (b0 == 0xFEu) {
            return;
        }

        uint8_t is_led_reg_off = (b0 >= 0x26u && b0 <= 0x2Bu && b1 == 0u) ? 1u : 0u;
        uint8_t is_cmd_led_off = (b0 == 0xFBu && b1 == 0u) ? 1u : 0u;

        uint32_t pm = irq_lock();
        if (st->cmd_count < CMD_SLOTS) {
            uint8_t h = st->cmd_head;
            st->cmd_q[h][0] = b0;
            st->cmd_q[h][1] = b1;
            h++;
            st->cmd_head = (h >= CMD_SLOTS) ? 0u : h;
            st->cmd_count++;
            st->last_w[0] = b0;
            st->last_w[1] = b1;
            if (b0 >= 0x26u && b0 <= 0x2Bu && b1 != 0u) {
                st->led_off_mask &= (uint8_t)(~(1u << (b0 - 0x26u)));
            }
        } else if (is_led_reg_off || is_cmd_led_off) {
            /* Neutralize any earlier queued LED-on writes for the target register(s) */
            uint8_t idx = st->cmd_tail;
            for (uint8_t k = 0u; k < st->cmd_count; k++) {
                uint8_t qr = st->cmd_q[idx][0];
                if ((is_led_reg_off && qr == b0)
                    || (is_cmd_led_off && (qr == 0x28u || qr == 0x2Bu || qr == 0xFBu))) {
                    st->cmd_q[idx][0] = 0xF4u; /* clean no-op */
                    st->cmd_q[idx][1] = 0x00u;
                }
                idx++;
                if (idx >= CMD_SLOTS) {
                    idx = 0u;
                }
            }
            if (is_led_reg_off) {
                st->led_off_mask |= (uint8_t)(1u << (b0 - 0x26u));
            } else {
                st->led_off_mask |= (uint8_t)(0x40u | (1u << 2) | (1u << 5));
            }
            st->last_w[0] = b0;
            st->last_w[1] = b1;
        } else {
            /* Queue full & non-LED-off: reject honestly without faking last_w */
            sat_inc8(&st->cmd_drops);
        }
        irq_unlock(pm);
        return;
    }

    STOCK_ATT_WRITE(uuid16, len, data);
}

/* HOOK_ACC_TICK: stays strictly inside Sector 46 when idle (acc_streaming==0, acc_hw_fast==0) */
SEC46_USED
void patch_acc_pre_tick(void) {
    patch03b_state_t *st = get_state();
    ensure_init(st);
    if (st->cleanup_req) {
        process_cleanup_main(st);
    }
    if (st->acc_streaming) {
        if (*RAM_BLE_CONN == 0u || (read_rep_cccd(SLOT_LIBRING_ACC) & 1u) == 0u) {
            uint32_t pm = irq_lock();
            st->acc_want = 0u;
            st->acc_streaming = 0u;
            st->acc_head = 0u;
            st->acc_tail = 0u;
            st->acc_count = 0u;
            irq_unlock(pm);
            restore_acc_timer_main(st);
            return;
        }
        (void)enter_acc_50hz_main(st);
    } else if (app_wants_acc()) {
        (void)enter_acc_50hz_main(st);      /* stage 4 app on: 50 Hz samples for lr_accel() */
    } else if (st->acc_hw_fast != 0u) {
        restore_acc_timer_main(st);
    }
}

/* HOOK_ACC_TAP: returns immediately inside Sector 46 when idle (acc_streaming==0) */
SEC46_USED
void patch_acc_on_batch(const int16_t *x_col, const int16_t *y_col, const int16_t *z_col, uint32_t fifo_src) {
    patch03b_state_t *st = get_state();
    if (st->magic == PATCH_MAGIC && !st->acc_streaming && app_wants_acc()) {
        uint8_t n = RAM_ACC_CTX[2];         /* stage 4 app: keep the latest sample */
        if (n > 0u && n <= 32u) {
            volatile int16_t *acc = (volatile int16_t *)(APP_ADDR + APP_OFF_ACC);
            acc[0] = x_col[n - 1u];
            acc[1] = y_col[n - 1u];
            acc[2] = z_col[n - 1u];
            (*(volatile uint8_t *)(APP_ADDR + APP_OFF_ACC_N))++;
            if (*(volatile uint8_t *)(APP_ADDR + APP_OFF_ACC_N) == 0u)
                *(volatile uint8_t *)(APP_ADDR + APP_OFF_ACC_N) = 1u;
        }
        return;
    }
    if (st->magic != PATCH_MAGIC || !st->acc_streaming) {
        return;
    }
    if (*RAM_BLE_CONN == 0u || (read_rep_cccd(SLOT_LIBRING_ACC) & 1u) == 0u) {
        uint32_t pm = irq_lock();
        st->acc_want = 0u;
        st->acc_streaming = 0u;
        st->acc_head = 0u;
        st->acc_tail = 0u;
        st->acc_count = 0u;
        if (st->acc_hw_fast != 0u) {
            st->cleanup_req |= CLEANUP_ACC;
        }
        irq_unlock(pm);
        return;
    }
    if ((fifo_src & 0x40u) || ((fifo_src & 0x1Fu) > 28u)) {
        sat_inc8(&st->acc_overrun);
    }
    uint8_t n = RAM_ACC_CTX[2];
    if (n > 32u) {
        n = 32u;
    }
    st->last_variant = RAM_ACC_CTX[9];
    uint32_t pm = irq_lock();
    if (st->acc_streaming) {
        for (uint8_t i = 0u; i < n; i++) {
            if (st->acc_count >= ACC_SLOTS) {
                sat_inc8(&st->acc_drops);
                sat_inc8(&st->conn_press);
            } else {
                uint8_t h = st->acc_head;
                st->acc_ring[h].x = x_col[i];
                st->acc_ring[h].y = y_col[i];
                st->acc_ring[h].z = z_col[i];
                h++;
                st->acc_head = (h >= ACC_SLOTS) ? 0u : h;
                st->acc_count++;
            }
        }
    }
    irq_unlock(pm);
}

/* HOOK_MAIN_LOOP: ZERO Sector 47 calls while idle/boot/OTA! */
SEC46_USED
void patch_main_step(void) {
    patch03b_state_t *st = get_state();
    ensure_init(st);
    app_main_step();

    if (*RAM_BLE_CONN == 0u) {
        if (st->acc_want || st->acc_streaming || st->ppg_want || st->ppg_active
            || st->cmd_count || st->fe_count || st->led_off_mask || st->opt_owned
            || st->ppg_timer_running || st->acc_hw_fast || st->cleanup_req) {
            uint32_t pm = irq_lock();
            st->acc_want = 0u;
            st->acc_streaming = 0u;
            st->acc_head = 0u;
            st->acc_tail = 0u;
            st->acc_count = 0u;
            st->ppg_want = 0u;
            st->ppg_active = 0u;
            st->ppg_poll_due = 0u;
            st->ppg_tx_len = 0u;
            st->cmd_head = 0u;
            st->cmd_tail = 0u;
            st->cmd_count = 0u;
            st->fe_count = 0u;
            st->led_off_mask = 0u;
            if (st->opt_owned || st->ppg_timer_running) {
                st->cleanup_req |= CLEANUP_PPG;
            }
            if (st->acc_hw_fast != 0u) {
                st->cleanup_req |= CLEANUP_ACC;
            }
            irq_unlock(pm);
            if (st->cleanup_req) {
                process_cleanup_main(st);
            }
            if (st->acc_hw_fast != 0u) {
                restore_acc_timer_main(st);
            }
        }
        return;
    }

    uint8_t did_cleanup = st->cleanup_req;
    if (did_cleanup) {
        process_cleanup_main(st);
    }

    /* Touch button, as the SR08: 1 byte (1 = touched) on every change, while subscribed.
     * The stock UI keeps the button (modes, display). */
    if ((st->sim_touch & SIM_TOUCH_IRQ) != 0u) {   /* simulated touch: what the pin IRQ does */
        st->sim_touch &= (uint8_t)~SIM_TOUCH_IRQ;
        STOCK_TOUCH_IRQ_CB();
    }
    uint8_t btn = (uint8_t)patch_touch_read(BTN_GPIO);
    if (btn != st->btn_last) {
        if ((read_rep_cccd(SLOT_LIBRING_BTN) & 1u) == 0u || STOCK_NOTIFY_SLOT(SLOT_LIBRING_BTN, 1u, &btn) != 0u) {
            st->btn_last = btn;   /* else: notify busy, retry at the next pass */
        }
    }

    /* Fast idle return inside Sector 46 when no sensor or recovery work is active */
    if (!st->acc_want && !st->acc_streaming && (st->acc_hw_fast == 0u || (did_cleanup & CLEANUP_ACC))
        && !st->ppg_want && !st->ppg_active && st->cmd_count == 0u && st->fe_count == 0u
        && st->led_off_mask == 0u && st->ppg_tx_len == 0u && st->acc_count == 0u && !st->conn_fast) {
        return;
    }

    sensor_step_active_main(st);
}

/* Link RSSI capture. The stock RX event handler 0x10009454 calls the ROM getter 0x5748 (modem
 * register 0x40030026, the `rssi` of the BLE lib's scan reports, ROM 0x1E8A) through the pointer at
 * 0x100095CC, right after a packet: the build points it here. Read later (e.g. from a BLE request)
 * the register holds an idle value. RAM above the stock stack and the app state, never touched by
 * the stock code: 0x20007FC0 u16 calls, +2 last value, +3 history index, +4..+35 last 32 values. */
#define RSSI_CAP             ((volatile uint8_t *)0x20007FC0u)
SEC46_USED uint32_t rssi_tap(void) {
    uint32_t v = *(volatile uint8_t *)0x40030026u;
    volatile uint8_t *c = RSSI_CAP;
    uint32_t n = (uint32_t)c[0] | ((uint32_t)c[1] << 8);
    n++;
    c[0] = (uint8_t)n;
    c[1] = (uint8_t)(n >> 8);
    c[2] = (uint8_t)v;
    uint32_t i = c[3] & 31u;
    c[4u + i] = (uint8_t)v;
    c[3] = (uint8_t)(i + 1u);
    return v;
}

/* Bulk memory read (Control Point [A4, a, b], then a read): a = region << 5 | offset bits 13..9,
 * b = offset bits 8..1 ... in 64-byte units: offset = ((a & 0x1F) << 8 | b) << 6. Regions: 0 mask ROM
 * (0x0, 64 KB), 1 RAM (0x20000000, 32 KB), 2 flash as mapped (0x10000000, 512 KB), 3 peripherals
 * (0x40000000, 256 KB: register reads may have side effects, read only known blocks). Returns up
 * to 128 B (MTU - 1), fewer at the region end, none past it. Read-only: the RSSI hunt, ROM study. */
SEC46_NOINLINE
static void bulk_reply(patch03b_state_t *st) {
    uint32_t a = st->diag_op & 0x7Fu;
    uint32_t reg = a >> 5;
    uint32_t off = (((a & 0x1Fu) << 8) | st->diag_arg) << 6;
    uint32_t base = 0x10000000u, size = 0x80000u;
    if (reg == 0u) {
        base = 0x00000000u;
        size = 0x10000u;
    } else if (reg == 1u) {
        base = 0x20000000u;
        size = 0x8000u;
    } else if (reg == 3u) {
        base = 0x40000000u; /* peripherals: link layer 0x40020000, modem 0x40030000 (RSSI search) */
        size = 0x40000u;
    }
    uint32_t n = 128u;
    uint32_t mtu = STOCK_GET_MTU();
    if (mtu < n + 1u)
        n = mtu > 1u ? mtu - 1u : 0u;
    if (off >= size)
        n = 0u;
    else if (off + n > size)
        n = size - off;
    STOCK_ATT_READ_RSP(n, (const uint8_t *)(uintptr_t)(base + off));
}

/* Control Point diagnostics (was the RWFit "A0" command hook in the 2.5.9 patch): the host
 * writes [A0, op, arg] to the Control Point, then reads it: 8 bytes [A0, op, ...] (zeros
 * for an unknown op). Read-only, no sensor access. */
SEC46_NOINLINE
static void diag_reply(patch03b_state_t *st, uint8_t *out_buf) {
    uint8_t op = st->diag_op;
    uint8_t arg = st->diag_arg;

    mem_zero(out_buf, 8u);
    out_buf[0] = 0xA0u;
    out_buf[1] = op;

    /* A0 00 <nonce> : PING (exact pxi_flash.py --verify-ping compatibility) */
    if (op == 0x00u) {
        out_buf[2] = 'S';
        out_buf[3] = '6';  /* SR16 2.5.5 patch */
        out_buf[4] = (uint8_t)(arg ^ 0x5Au);
        out_buf[5] = (uint8_t)(arg + 0x11u);
        out_buf[6] = *RAM_HX3918_ID;
        out_buf[7] = RAM_ACC_STATE[1];
        return;
    }

    /* A0 18 <sector> : read-only flash sector summary (which parts of the 512 KB flash hold data).
     * Sector n = physical 0x1000 * n, read with the ROM flash_read 0x5359(addr, len, buf) (as
     * 0x1001ECCC does), 64 B at a time with IRQs off. Reply: [2..3] bytes != 0xFF, [4..5] sum16 of
     * all bytes, [6] first and [7] last used offset / 16 (0, 0 if the sector is erased). */
    if (op == 0x18u) {
        uint8_t buf[64];
        uint32_t base = (uint32_t)arg << 12, used = 0u, sum = 0u, first = 0u, last = 0u;
        for (uint32_t o = 0u; o < 4096u; o += 64u) {
            uint32_t pm = irq_lock();
            ROM_FLASH_READ(base + o, 64u, buf);
            irq_unlock(pm);
            for (uint32_t i = 0u; i < 64u; i++) {
                uint32_t v = buf[i];
                sum += v;
                if (v != 0xFFu) {
                    if (used == 0u)
                        first = (o + i) >> 4;
                    last = (o + i) >> 4;
                    used++;
                }
            }
        }
        out_buf[2] = (uint8_t)used;
        out_buf[3] = (uint8_t)(used >> 8);
        out_buf[4] = (uint8_t)sum;
        out_buf[5] = (uint8_t)(sum >> 8);
        out_buf[6] = (uint8_t)first;
        out_buf[7] = (uint8_t)last;
        return;
    }

    /* A0 01 <page> : Read-only Flash map & live sensor/BLE diagnostics */
    if (op == 0x01u) {
        uint32_t layout_ptr = RAM_PXI_CFG[3];
        out_buf[2] = arg;
        out_buf[3] = 0x3Bu;
        if (arg == 0u) {
            out_buf[4] = (uint8_t)(layout_ptr & 0xFFu);
            out_buf[5] = (uint8_t)((layout_ptr >> 8) & 0xFFu);
            out_buf[6] = (uint8_t)((layout_ptr >> 16) & 0xFFu);
            out_buf[7] = (uint8_t)((layout_ptr >> 24) & 0xFFu);
            return;
        }
        if (arg >= 1u && arg <= 6u) {
            static const uint8_t k_offs[6] = {0x0Au, 0x10u, 0x14u, 0x18u, 0x1Cu, 0x20u};
            if (layout_ptr != 0u) {
                read_bytes_safe(layout_ptr + k_offs[arg - 1u], &out_buf[4], 4u);
            }
            return;
        }
        if (arg == 7u) {
            uint32_t gatt_tbls = RAM_PXI_CFG[6];
            if (gatt_tbls != 0u) {
                read_bytes_safe(gatt_tbls, &out_buf[4], 4u);
            }
            return;
        }
        if (arg == 8u) {
            uint16_t mtu = STOCK_GET_MTU();
            out_buf[3] = st->adv_built;
            out_buf[4] = (uint8_t)(mtu & 0xFFu);
            out_buf[5] = (uint8_t)(mtu >> 8);
            out_buf[6] = (uint8_t)(read_rep_cccd(SLOT_LIBRING_ACC) & 0xFFu);
            out_buf[7] = (uint8_t)(read_rep_cccd(SLOT_LIBRING_PPG) & 0xFFu);
            return;
        }
        if (arg == 9u) {
            out_buf[3] = st->opt_owned;
            out_buf[4] = st->ppg_active;
            out_buf[5] = st->acc_streaming;
            out_buf[6] = st->acc_hw_fast;
            out_buf[7] = st->ppg_mode;
            return;
        }
        if (arg == 10u) {
            out_buf[3] = (uint8_t)(st->ppg_sent & 0xFFu);
            out_buf[4] = (uint8_t)(st->ppg_sent >> 8);
            out_buf[5] = (uint8_t)(st->acc_sent & 0xFFu);
            out_buf[6] = (uint8_t)(st->acc_sent >> 8);
            out_buf[7] = st->acc_drops;
            return;
        }
        if (arg == 11u) {
            uint16_t mv = *RAM_BATT_MV;
            out_buf[3] = (uint8_t)(mv & 0xFFu);
            out_buf[4] = (uint8_t)(mv >> 8);
            out_buf[5] = *RAM_BATT_PCT;
            out_buf[6] = st->ppg_drops;
            out_buf[7] = st->cmd_drops;
            return;
        }
        if (arg == 12u) {
            out_buf[3] = st->conn_fast;
            out_buf[4] = st->conn_press;
            out_buf[5] = st->acc_count;
            out_buf[6] = st->acc_drops;
            out_buf[7] = st->acc_overrun;
            return;
        }
        return;
    }
    /* A0 op arg, op 2..23: RAM peek, 6 bytes at 0x20000000 + (op-2)*0x600 + arg*6 (read-only) */
    if (op >= 2u && op <= 23u) {
        uint32_t a = 0x20000000u + (uint32_t)(op - 2u) * 0x600u + (uint32_t)arg * 6u;
        if (a + 6u <= 0x20008000u) {
            const volatile uint8_t *m = (const volatile uint8_t *)a;
            for (uint32_t i = 0u; i < 6u; i++) {
                out_buf[2u + i] = m[i];
            }
        }
        return;
    }
    out_buf[0] = 0u;   /* unknown op */
    out_buf[1] = 0u;
}

/* ==================== SECTOR 47 ON-DEMAND SENSOR ENGINE ==================== */

SEC47_NOINLINE
static void hx_wreg_raw(uint8_t reg, uint8_t val) {
    STOCK_HX_I2C_WRITE(HX_I2C_ADDR8, reg, 1u, &val);
}

SEC47_NOINLINE
static uint8_t hx_rreg_raw(uint8_t reg) {
    uint8_t val = 0u;
    STOCK_HX_I2C_READ(HX_I2C_ADDR8, reg, 1u, &val);
    return val;
}

SEC47_NOINLINE
static void hx_burst_raw(uint8_t reg, uint8_t *buf, uint32_t len) {
    STOCK_HX_I2C_READ(HX_I2C_ADDR8, reg, len, buf);
}

SEC47_NOINLINE
static void hx_leds_off_raw(void) {
    for (uint8_t r = 0x26u; r <= 0x2Bu; r++) {
        hx_wreg_raw(r, 0u);
    }
}

SEC47_NOINLINE
static void hx_power_down_raw(void) {
    hx_leds_off_raw();
    hx_wreg_raw(0x6Au, 0u);
    hx_wreg_raw(0x16u, 0u);
    hx_wreg_raw(0x01u, 1u);
    *RAM_HX_MODE_CACHE = 0xFFu;
}

SEC47_NOINLINE
static void hx_fifo_reset_raw(patch03b_state_t *st, uint8_t ctrl) {
    hx_wreg_raw(0x3Du, 0u);
    STOCK_DELAY_MS(5u);
    hx_wreg_raw(0x3Du, ctrl);
    st->fifo_first_read = 1u;
}

SEC47_NOINLINE
static void hx_apply_mode_main(patch03b_state_t *st, uint8_t mode) {
    mode = (mode != 0u) ? 1u : 0u;
    st->ppg_mode = mode;
    st->reg18_per_l = 0x00u;
    st->reg19_per_h = 0x05u; /* 25 Hz default (0x0500 = 1280) */
    st->reg28_cur = 0u;

    hx_wreg_raw(0x16u, 0x0Fu);
    hx_wreg_raw(0x17u, 0xFFu); /* full OSR 1024 on all 4 phases */
    hx_wreg_raw(0x18u, 0x00u);
    hx_wreg_raw(0x19u, 0x05u);
    hx_wreg_raw(0x1Cu, 0x40u);
    hx_wreg_raw(0x1Du, 0x20u);
    hx_wreg_raw(0x1Eu, 0x40u);
    hx_wreg_raw(0x1Fu, 0x20u);
    /* HR/TX enables phase 0+2 LEDs (0xAF); SpO2 keeps phase 0 dark (0x7F) */
    hx_wreg_raw(0x23u, mode ? 0x7Fu : 0xAFu);
    for (uint8_t r = 0x26u; r <= 0x2Fu; r++) {
        hx_wreg_raw(r, 0u);
    }
    if (st->led_sel != 0u) {
        hx_wreg_raw(0x2Bu, (uint8_t)(st->led_sel & 0xF0u));
    }
    hx_wreg_raw(0x3Eu, 0x20u);
    hx_fifo_reset_raw(st, mode ? 0x80u : 0x83u);
}

/* Configured rate floor(3200000 / period) via 16-step shift-subtract (no __aeabi_uidiv) */
SEC47_NOINLINE
static uint16_t compute_rate_x100(uint16_t period) {
    if (period < 320u) {
        return 10000u;
    }
    uint32_t rem = 3200000u;
    uint32_t d = period;
    uint16_t q = 0u;
    for (int32_t b = 15; b >= 0; b--) {
        uint32_t shifted = d << (uint32_t)b;
        if (rem >= shifted) {
            rem -= shifted;
            q |= (uint16_t)(1u << (uint32_t)b);
        }
    }
    return q;
}

SEC47_NOINLINE
static void stop_ppg_timer_main(patch03b_state_t *st) {
    if (st->ppg_timer_running) {
        STOCK_TIMER_STOP(st->opt_timer_node);
        st->ppg_timer_running = 0u;
    }
}

SEC47_NOINLINE
static void restore_acc_timer_main(patch03b_state_t *st) {
    if (st->acc_hw_fast != 0u) {
        void *acc_tmr = *FLASH_ACC_TIMER_PP;
        if (acc_tmr != NULL) {
            STOCK_TIMER_STOP(acc_tmr);
            if (STOCK_TIMER_START(acc_tmr, ACC_TICKS_500MS, NULL) != 0u) {
                st->acc_hw_fast = 0u;
            } else {
                st->acc_hw_fast = 2u; /* retry 500 ms recovery on next tick */
            }
        } else {
            st->acc_hw_fast = 0u;
        }
    }
}

SEC47_NOINLINE
static uint8_t enter_acc_50hz_main(patch03b_state_t *st) {
    RAM_ACC_STATE[ACC_STATE_IDLE_CNT] = 0u;
    RAM_ACC_CTX[0x18] = 0u; /* disable stock 2x decimation */
    if (st->acc_hw_fast != 1u) {
        STOCK_ACC_SET_MODE(1u); /* CTRL1=0x47 (50 Hz), FIFO stream 0x2E=0x5F */
        void *acc_tmr = *FLASH_ACC_TIMER_PP;
        if (acc_tmr != NULL) {
            STOCK_TIMER_STOP(acc_tmr);
            if (STOCK_TIMER_START(acc_tmr, ACC_TICKS_FAST, NULL) == 0u) {
                if (STOCK_TIMER_START(acc_tmr, ACC_TICKS_500MS, NULL) != 0u) {
                    st->acc_hw_fast = 0u;
                } else {
                    st->acc_hw_fast = 2u;
                }
                return 0u;
            }
        }
        st->acc_hw_fast = 1u;
    } else if (RAM_ACC_CTX[0x0B] == 0u) {
        STOCK_ACC_SET_MODE(1u);
    }
    return 1u;
}

SEC47_NOINLINE
static void release_hx_main(patch03b_state_t *st) {
    stop_ppg_timer_main(st);
    uint32_t pm = irq_lock();
    st->ppg_active = 0u;
    st->ppg_poll_due = 0u;
    st->ppg_tx_len = 0u;
    irq_unlock(pm);
    if (st->opt_owned) {
        hx_power_down_raw();
        st->opt_owned = 0u;
    }
}

SEC47_NOINLINE
static uint8_t acquire_hx_main(patch03b_state_t *st) {
    if (st->opt_owned) {
        return 1u;
    }
    stop_ppg_timer_main(st);
    st->opt_owned = 0u;
    STOCK_HX_INIT();
    STOCK_HX_SET_MODE(2u);
    if (*RAM_BLE_CONN == 0u) {
        hx_power_down_raw();
        return 0u;
    }
    st->opt_owned = 1u;
    st->led_sel = 0u;
    hx_apply_mode_main(st, 0u);
    return 1u;
}

/* 100 ms app_timer callback: ONLY sets main-loop flag (ZERO I2C inside callback!) */
SEC47_USED
void patch_ppg_on_timer(void *ctx) {
    (void)ctx;
    patch03b_state_t *st = get_state();
    if (st->magic == PATCH_MAGIC && st->opt_owned && st->ppg_active) {
        st->ppg_poll_due = 1u;
    }
}

SEC47_NOINLINE
static uint8_t exec_one_cmd_main(patch03b_state_t *st) {
    uint32_t pm = irq_lock();
    if (st->cmd_count == 0u) {
        irq_unlock(pm);
        return 0u;
    }
    uint8_t t = st->cmd_tail;
    uint8_t b0 = st->cmd_q[t][0];
    uint8_t b1 = st->cmd_q[t][1];
    t++;
    st->cmd_tail = (t >= CMD_SLOTS) ? 0u : t;
    st->cmd_count--;
    irq_unlock(pm);

    if (!acquire_hx_main(st)) {
        return 0u;
    }

    if (b0 == 0xFCu) {
        /* Manual-current firmware: no on-ring AGC loop; accept cleanly as no-op */
        return 1u;
    }
    if (b0 == 0xFBu) {
        st->led_sel = (uint8_t)(b1 & 0xF0u);
        if (st->led_sel == 0u) {
            st->reg28_cur = 0u;
            hx_wreg_raw(0x28u, 0u);
            hx_wreg_raw(0x2Bu, 0u);
        } else {
            hx_wreg_raw(0x2Bu, st->led_sel);
        }
        return 1u;
    }
    if (b0 == 0xFAu) {
        hx_apply_mode_main(st, b1);
        return 1u;
    }
    if (b0 == 0xF4u) {
        /* Display control (SY01 has no 7-segment display): clean no-op */
        return 1u;
    }

    /* Raw 2-byte HX3918 register write [reg, val] */
    if (b0 == 0x18u) {
        st->reg18_per_l = b1;
    } else if (b0 == 0x19u) {
        st->reg19_per_h = b1;
    } else if (b0 == 0x28u) {
        st->reg28_cur = b1;
    }
    hx_wreg_raw(b0, b1);
    return 1u;
}

SEC47_NOINLINE
static void exec_pending_fe_main(patch03b_state_t *st) {
    uint32_t pm = irq_lock();
    uint8_t cnt = st->fe_count;
    uint8_t start = st->fe_start;
    if (cnt == 0u || st->ppg_tx_len != 0u) {
        irq_unlock(pm);
        return;
    }
    st->fe_count = 0u;
    irq_unlock(pm);

    if (!acquire_hx_main(st)) {
        return;
    }
    if (cnt > 16u) {
        cnt = 16u;
    }
    /* Exact user_proxr.c:639 format: [0xFE, start, count, reg_bytes[0..count-1]] */
    st->ppg_pkt[0] = 0xFEu;
    st->ppg_pkt[1] = start;
    st->ppg_pkt[2] = cnt;
    hx_burst_raw(start, &st->ppg_pkt[3], cnt);
    st->ppg_tx_len = (uint8_t)(3u + cnt);
}

SEC47_NOINLINE
static void flush_urgent_led_off_main(patch03b_state_t *st) {
    uint32_t pm = irq_lock();
    uint8_t mask = st->led_off_mask;
    st->led_off_mask = 0u;
    irq_unlock(pm);

    if (mask == 0u || !st->opt_owned) {
        return;
    }
    if (mask & 0x40u) {
        st->led_sel = 0u;
        st->reg28_cur = 0u;
    }
    for (uint8_t k = 0u; k < 6u; k++) {
        if (mask & (uint8_t)(1u << k)) {
            if (k == 2u) {
                st->reg28_cur = 0u;
            }
            hx_wreg_raw((uint8_t)(0x26u + k), 0u);
        }
    }
}

SEC47_NOINLINE
static void poll_ppg_fifo_main(patch03b_state_t *st) {
    uint16_t mtu = STOCK_GET_MTU();
    /* Need ATT payload >= 38 B (35 B header + >= 1 sample of 3 B) -> MTU >= 41 */
    if (mtu < 41u) {
        st->ppg_poll_due = 0u;
        sat_inc8(&st->ppg_drops);
        return;
    }
    uint32_t max_payload = (uint32_t)(mtu - 3u);
    if (max_payload > 83u) {
        max_payload = 83u;
    }
    /* Exact floor((max_payload - 35) / 3) for 3..48 without __aeabi_uidiv */
    uint8_t max_n = (uint8_t)(((max_payload - 35u) * 171u) >> 9);
    if (max_n > 16u) {
        max_n = 16u;
    }

    uint8_t orig_count = hx_rreg_raw(0x40u);
    if (orig_count > 64u) {
        st->ppg_poll_due = 0u;
        sat_inc8(&st->ppg_drops);
        return;
    }

    uint8_t *b = st->ppg_pkt;
    mem_zero(b, 35u);
    uint8_t avail = orig_count;
    uint8_t n = 0u;

    if (avail >= 2u) {
        if (st->fifo_first_read) {
            uint8_t dummy[3];
            hx_burst_raw(0x41u, dummy, 3u);
            st->fifo_first_read = 0u;
            avail--;
        }
        if (avail >= 2u) {
            n = (uint8_t)(avail - 1u);
            if (n > max_n) {
                n = max_n;
            }
            if (n > 0u) {
                hx_burst_raw(0x41u, &b[35], (uint32_t)n * 3u);
            }
        }
    }

    if (orig_count >= 64u) {
        uint8_t ctrl = hx_rreg_raw(0x3Du);
        if (ctrl == 0u) {
            ctrl = st->ppg_mode ? 0x80u : 0x83u;
        }
        hx_fifo_reset_raw(st, ctrl);
        sat_inc8(&st->ppg_drops);
        st->ppg_poll_due = 0u;
    } else if (n > 0u && n == max_n && avail > (uint8_t)(max_n + 2u)) {
        /* Real backlog remaining (>= 1 sample drained): continue draining after TX */
        st->ppg_poll_due = 1u;
    } else {
        st->ppg_poll_due = 0u;
    }

    /* Populate LibRing 35-byte header (agc_state=0 honestly reflects manual mode) */
    b[0] = st->ppg_seq;
    b[1] = n;
    b[2] = orig_count;
    b[3] = st->reg28_cur;
    b[6] = (uint8_t)(st->led_sel & 0xF0u);

    uint8_t led_flag = st->ppg_mode ? 2u : 1u;
    uint8_t amb_flag = st->ppg_mode ? 0u : 3u;
    for (uint8_t k = 0u; k < n; k++) {
        const uint8_t *p = &b[35u + 3u * (uint32_t)k];
        uint8_t fl = (uint8_t)((p[2] >> 5) & 3u);
        if (fl == led_flag) {
            b[7] = p[0];
            b[8] = p[1];
            b[9] = (uint8_t)(p[2] & 0x1Fu);
        } else if (fl == amb_flag) {
            b[10] = p[0];
            b[11] = p[1];
            b[12] = (uint8_t)(p[2] & 0x1Fu);
        }
    }

    uint16_t period = (uint16_t)(((uint16_t)st->reg19_per_h << 8) | st->reg18_per_l);
    uint16_t rate_x100 = compute_rate_x100(period);
    b[16] = (uint8_t)(rate_x100 & 0xFFu);
    b[17] = (uint8_t)(rate_x100 >> 8);
    b[19] = (uint8_t)(st->ppg_mode & 0x0Fu);

    st->ppg_tx_len = (uint8_t)(35u + 3u * (uint32_t)n);
}

SEC47_NOINLINE
static uint8_t try_send_ppg(patch03b_state_t *st) {
    uint8_t len = st->ppg_tx_len;
    if (len == 0u || (read_rep_cccd(SLOT_LIBRING_PPG) & 1u) == 0u) {
        return 0u;
    }
    uint16_t mtu = STOCK_GET_MTU();
    if (mtu < (uint16_t)(len + 3u)) {
        st->ppg_tx_len = 0u;
        sat_inc8(&st->ppg_drops);
        return 0u;
    }
    if (STOCK_NOTIFY_SLOT(SLOT_LIBRING_PPG, len, st->ppg_pkt) != 0u) {
        if (len >= 35u) {
            st->ppg_seq++;
            st->ppg_sent++;
        }
        st->ppg_tx_len = 0u;
        return 1u;
    }
    return 0u;
}

SEC47_NOINLINE
static uint8_t try_send_acc(patch03b_state_t *st) {
    uint32_t pm = irq_lock();
    if (!st->acc_streaming || st->acc_count == 0u) {
        irq_unlock(pm);
        return 0u;
    }
    uint8_t old_tail = st->acc_tail;
    acc_sample_t s = st->acc_ring[old_tail];
    irq_unlock(pm);

    if ((read_rep_cccd(SLOT_LIBRING_ACC) & 1u) == 0u) {
        return 0u;
    }

    uint16_t ux = (uint16_t)(int16_t)(s.x >> 2);
    uint16_t uy = (uint16_t)(int16_t)(s.y >> 2);
    uint16_t uz = (uint16_t)(int16_t)(s.z >> 2);

    uint8_t acc[8];
    acc[0] = (uint8_t)(ux >> 8);
    acc[1] = (uint8_t)(ux & 0xFFu);
    acc[2] = (uint8_t)(uy >> 8);
    acc[3] = (uint8_t)(uy & 0xFFu);
    acc[4] = (uint8_t)(uz >> 8);
    acc[5] = (uint8_t)(uz & 0xFFu);
    acc[6] = 3u;    /* +-16 g */
    acc[7] = 127u;  /* unknown link RSSI */

    if (STOCK_NOTIFY_SLOT(SLOT_LIBRING_ACC, 8u, acc) != 0u) {
        pm = irq_lock();
        if (st->acc_streaming && st->acc_count > 0u && st->acc_tail == old_tail) {
            uint8_t nt = (uint8_t)(old_tail + 1u);
            st->acc_tail = (nt >= ACC_SLOTS) ? 0u : nt;
            st->acc_count--;
            st->acc_sent++;
        }
        irq_unlock(pm);
        return 1u;
    }
    return 0u;
}

SEC47_NOINLINE
static void sensor_step_active_main(patch03b_state_t *st) {
    /* Keep 500 ms ACC timer recovery retrying if needed */
    if (st->acc_hw_fast == 2u || (!st->acc_want && st->acc_hw_fast != 0u && !app_wants_acc())) {
        restore_acc_timer_main(st);
    }

    /* Activate 50 Hz ACC when subscribed */
    if (st->acc_want && !st->acc_streaming) {
        if ((read_rep_cccd(SLOT_LIBRING_ACC) & 1u) != 0u) {
            uint32_t pm = irq_lock();
            st->acc_head = 0u;
            st->acc_tail = 0u;
            st->acc_count = 0u;
            st->acc_streaming = 1u;
            irq_unlock(pm);
            if (!enter_acc_50hz_main(st)) {
                st->acc_streaming = 0u;
            }
        } else {
            st->acc_want = 0u;
        }
    }

    /* Activate HX3918 + 100 ms poll timer when PPG CCCD subscribed */
    if (st->ppg_want && !st->ppg_active) {
        if ((read_rep_cccd(SLOT_LIBRING_PPG) & 1u) != 0u) {
            if (acquire_hx_main(st)) {
                if (!st->ppg_timer_created) {
                    void *tmr_ptr = (void *)st->opt_timer_node;
                    if (STOCK_TIMER_CREATE(&tmr_ptr, 1u, patch_ppg_on_timer) != 0u) {
                        st->ppg_timer_created = 1u;
                    }
                }
                if (st->ppg_timer_created) {
                    if (STOCK_TIMER_START(st->opt_timer_node, PPG_TICKS_100MS, NULL) != 0u) {
                        st->ppg_timer_running = 1u;
                        st->ppg_active = 1u;
                        st->ppg_seq = 0u;
                        st->ppg_poll_due = 0u;
                    }
                }
            }
        } else {
            st->ppg_want = 0u;
        }
    }

    /* Drain ALL queued register writes (NEVER blocked by BLE TX!) then urgent LED-off bypass */
    for (uint8_t n = 0u; n < CMD_SLOTS && st->cmd_count > 0u; n++) {
        if (!exec_one_cmd_main(st)) {
            break;
        }
    }
    if (st->led_off_mask != 0u) {
        flush_urgent_led_off_main(st);
    }

    /* Service pending [0xFE, start, count] readback once TX slot is free */
    if (st->fe_count != 0u && st->ppg_tx_len == 0u) {
        exec_pending_fe_main(st);
    }

    /* Drain HX3918 FIFO on 100 ms tick when TX buffer is free */
    if (st->ppg_poll_due && st->ppg_tx_len == 0u && st->opt_owned && st->ppg_active) {
        if ((read_rep_cccd(SLOT_LIBRING_PPG) & 1u) != 0u) {
            poll_ppg_fifo_main(st);
        } else {
            st->ppg_poll_due = 0u;
        }
    }

    /* Fairly alternate PPG and ACC notifications without starving either stream */
    if (st->tx_turn == 0u) {
        if (!try_send_ppg(st)) {
            (void)try_send_acc(st);
        }
        st->tx_turn = 1u;
    } else {
        if (!try_send_acc(st)) {
            (void)try_send_ppg(st);
        }
        st->tx_turn = 0u;
    }

    /* 2.1.4: the main loop runs about once per connection event (live: 22.5 ms), so one
     * sample per pass gives only ~44 Hz and overflows the ring: drain up to 3 more */
    for (uint8_t k = 0u; k < 3u && st->acc_count > 0u; k++) {
        if (!try_send_acc(st)) {
            break;
        }
    }

    /* Live 2.1.4: one notification per connection event at most. While streaming, ask the
     * host for 7.5-10 ms (50 Hz accel + 10 Hz PPG packets of several LL fragments); back to
     * 30-50 ms when both streams stop. The host may refuse (Apple: min >= 15 ms) or lose the
     * request (seen with Chrome on Linux, at the link setup): while accel samples keep being
     * dropped (CONN_RETRY_DROPS, ~0.3 s at 50 Hz), ask again, alternating 7.5-10 ms and an
     * Apple-safe 15-30 ms. Streaming works in every case, slower. */
    uint8_t streaming = (uint8_t)(st->acc_streaming || st->ppg_active);
    uint8_t want = 0u;
    uint8_t mode = (uint8_t)(st->conn_fast & 3u);
    if (!streaming) {
        want = (mode != 0u) ? 3u : 0u;              /* 3: back to 30-50 ms */
    } else if (mode == 0u) {
        want = 1u;
    } else if (st->conn_press >= CONN_RETRY_DROPS) {
        want = (mode == 1u) ? 2u : 1u;
    }
    if (want != 0u) {
        uint16_t p[4];
        static const uint8_t iv[4][2] = {{0u, 0u}, {6u, 8u}, {12u, 24u}, {24u, 40u}};
        p[0] = iv[want][0];            /* min interval, 1.25 ms units */
        p[1] = iv[want][1];            /* max interval */
        p[2] = 0u;                     /* latency */
        p[3] = 400u;                   /* supervision timeout, 10 ms units (stock value) */
        STOCK_CONN_PARAM(p);
        uint32_t pm = irq_lock();
        st->conn_press = 0u;
        irq_unlock(pm);
        if (want == 3u) {
            st->conn_fast = 0u;
        } else {
            uint8_t retries = (uint8_t)(st->conn_fast >> 2);
            if (mode != 0u && retries < 63u) {
                retries++;
            }
            st->conn_fast = (uint8_t)((retries << 2) | want);
        }
    }
}

/* ==================== NAKED TRAMPOLINES (12 TRAMPOLINES / 13 HOOK SITES) ====================
 * Comments: SY01 2.1.4 hook sites (2.5.9 in brackets). The SR16 2.5.5 sites and callees are in
 * build.py HOOKS (the builder checks the original bytes); the ldr literals below are SR16 2.5.5. */

#define TRAMPOLINE __attribute__((naked, used, section(".text.entry")))

/* HOOK_BOOT 0x1001AD32 [0x1001C7E2], replacing `bl 0x1001C660` */
TRAMPOLINE
void trampoline_boot(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "ldr   r0, =0x1001DAB5\n"
        "blx   r0\n"
        "bl    patch_boot_init\n"
        "pop   {r4, pc}\n"
        ".ltorg\n"
    );
}

/* HOOK_ADV_SET 0x1000BEAE [0x1000AD2E] (SR16 0x1000AA3A), replacing `bl set_adv(adv_buf, adv_len, sr_buf, sr_len)` */
TRAMPOLINE
void trampoline_adv_set(void) {
#if PATCH_ADV_PASSTHRU
    __asm__ volatile(
        "push  {r4, lr}\n"
        "bl    patch_adv_passthru\n"
        "pop   {r4, pc}\n"
    );
#else
    __asm__ volatile(
        "push  {r4, lr}\n"
        "mov   r1, r2\n"
        "bl    patch_adv_set\n"
        "movs  r0, #1\n"
        "pop   {r4, pc}\n"
    );
#endif
}

/* HOOK_ATT_READ 0x1000C138 [0x1000AFC6], replacing `bl 0x1000BD54(r0, r1)` */
TRAMPOLINE
void trampoline_att_read(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "bl    patch_att_read\n"
        "pop   {r4, pc}\n"
    );
}

/* HOOK_ATT_WRITE 0x1000C194 [0x1000B022], replacing `bl 0x1001E96C(uuid16, len, data)` */
TRAMPOLINE
void trampoline_att_write(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "bl    patch_att_write\n"
        "pop   {r4, pc}\n"
    );
}

/* HOOK_MAIN_LOOP 0x1001ADD0 [0x1001C890], replacing `bl 0x1000D4D8` */
TRAMPOLINE
void trampoline_main_loop(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "ldr   r0, =0x1000D235\n"
        "blx   r0\n"
        "bl    patch_main_step\n"
        "pop   {r4, pc}\n"
        ".ltorg\n"
    );
}

/* HOOK_TOUCH_READ (SR16 0x1001976C, 0x1002AFF8), replacing `bl gpio_read(10)` */
TRAMPOLINE
void trampoline_touch_read(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "bl    patch_touch_read\n"
        "pop   {r4, pc}\n"
    );
}

/* HOOK_CHARGER (6 SR16 sites), replacing `bl charger_detect()` */
TRAMPOLINE
void trampoline_charger(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "bl    patch_charger\n"
        "pop   {r4, pc}\n"
    );
}

/* HOOK_CONN_SLOW (SR16 0x1000ACA4, 0x1000F228), replacing `bl conn_param(p)` (return unused) */
TRAMPOLINE
void trampoline_conn_gate(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "bl    patch_conn_gate\n"
        "pop   {r4, pc}\n"
    );
}

/* HOOK_DISCONNECT 0x1000C0BC [0x1000AF3C], replacing `bl 0x1001E128` */
TRAMPOLINE
void trampoline_disconnect(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "ldr   r0, =0x1001FC25\n"
        "blx   r0\n"
        "bl    patch_on_disconnect\n"
        "pop   {r4, pc}\n"
        ".ltorg\n"
    );
}

/* HOOK_CCCD 0x1000C09E [0x1000AF1E], replacing `bl 0x1001E8A8(handle, val)` */
TRAMPOLINE
void trampoline_cccd(void) {
    __asm__ volatile(
        "push  {r4, r5, r6, lr}\n"
        "mov   r4, r0\n"
        "mov   r5, r1\n"
        "ldr   r2, =0x10020421\n"
        "blx   r2\n"
        "mov   r0, r4\n"
        "mov   r1, r5\n"
        "bl    patch_on_cccd_write\n"
        "pop   {r4, r5, r6, pc}\n"
        ".ltorg\n"
    );
}

/* HOOK_ACC_TICK 0x10009668 [0x10006584], replacing `bl 0x10007F74` -- keeps its r0 return */
TRAMPOLINE
void trampoline_acc_tick(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "bl    patch_acc_pre_tick\n"
        "ldr   r0, =0x10005281\n"
        "blx   r0\n"
        "pop   {r4, pc}\n"
        ".ltorg\n"
    );
}

/* HOOK_ACC_TAP 0x1000847A [0x1000597A] in FUN_100081D8(x=r5, y=r6, z=r4), replacing
 * `ldr r0,[pc,#0x168] (=0x200025B4); ldrb r1,[r0,#9]` */
TRAMPOLINE
void trampoline_acc_tap(void) {
    __asm__ volatile(
        "push  {r4, r5, r6, lr}\n"
        "mov   r3, sp\n"
        "ldrb  r3, [r3, #24]\n"   /* caller [sp, #8] = SC7A20 0x2F FIFO_SRC_REG */
        "mov   r0, r5\n"
        "mov   r1, r6\n"
        "mov   r2, r4\n"
        "bl    patch_acc_on_batch\n"
        "ldr   r0, =0x200025E0\n"
        "ldrb  r1, [r0, #9]\n"
        "pop   {r4, r5, r6, pc}\n"
        ".ltorg\n"
    );
}

/* HOOK_HX_WREG 0x1001847E [0x10019CB2], sole caller of 0x10006254: gate stock HX3918 writes */
TRAMPOLINE
void trampoline_hx_wreg_gate(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "ldr   r4, =0x20007DC0\n"
        "ldrb  r4, [r4, #4]\n"    /* opt_owned at +4 */
        "cmp   r4, #1\n"
        "beq   1f\n"
        "ldr   r4, =0x100037A5\n"
        "blx   r4\n"
        "1:\n"
        "pop   {r4, pc}\n"
        ".ltorg\n"
    );
}

/* HOOK_HX_RREG 0x10017B82 [0x1001935E] & HOOK_HX_BURST 0x10015B9C [0x10017340], sole callers
 * of 0x10006206: gate stock HX3918 reads (zero-filled while the patch owns the sensor) */
TRAMPOLINE
void trampoline_hx_read_gate(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "ldr   r4, =0x20007DC0\n"
        "ldrb  r4, [r4, #4]\n"    /* opt_owned at +4 */
        "cmp   r4, #1\n"
        "beq   1f\n"
        "ldr   r4, =0x10003757\n"
        "blx   r4\n"
        "pop   {r4, pc}\n"
        "1:\n"
        "movs  r4, #0\n"
        "2:\n"
        "cmp   r2, #0\n"
        "beq   3f\n"
        "subs  r2, #1\n"
        "strb  r4, [r3, r2]\n"
        "b     2b\n"
        "3:\n"
        "pop   {r4, pc}\n"
        ".ltorg\n"
    );
}

/* HOOK_HX_TICK 0x1001C14C [0x1001E6EC], sole caller of 0x10017560: gate the stock PPG tick */
TRAMPOLINE
void trampoline_hx_tick_gate(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "ldr   r4, =0x20007DC0\n"
        "ldrb  r4, [r4, #4]\n"    /* opt_owned at +4 */
        "cmp   r4, #1\n"
        "beq   1f\n"
        "ldr   r4, =0x100186D1\n"
        "blx   r4\n"
        "1:\n"
        "pop   {r4, pc}\n"
        ".ltorg\n"
    );
}

/* ---------------------------------------------------------------- stage 4: app (app/main.c)
 * The display timer interrupt (0x10020F74, every 5th tick) calls the stock refresh 0x1001A660 (stock
 * UI drawing + one cell scan). HOOK_DISPLAY replaces that call: while the app owns the screen, its
 * own scan lights one cell per call from the app's OWN screen buffer (the stock UI keeps drawing into
 * the stock framebuffer 0x20002C9C, unseen), with a per-dot on-time = 16 grey levels: app_led() is
 * the stock led_on 0x1001A2CC (pin table 0x1002B6BF, mirrored index unless [0x200021E0] != 0 or the
 * page [0x200021E3] is 0x19; drive 0x10016504, release 0x10016360) with its on-time delay
 * 0x1001E27C(n) taken from APP_ONTIME[level] instead of the brightness byte 0x2000235A (stock n:
 * 1 / 10 / 20 for brightness 1 / 2 / 3).
 * The stock screen timeout is held off: the UI tick 0x10019E28 counts idle ticks in the halfword
 * 0x200021F8 and turns the screen off (0x1001A818) at the limit from 0x1001ED6C (5 by default;
 * actions at counts 1, 2, 5): the app caps the count at 3.
 * Control Point [A2, 1, 0] = app on, [A2, 0, 0] = off; the app keeps running after a disconnect
 * (standalone animations); a long press or a reboot also stops it.
 * Off = screen off, the stock way: the app goes blank ("closing") and sets the idle count to
 * APP_IDLE_CLOSE, so the next UI tick turns the screen off through its own timeout path; the next
 * screen-on resets the count (0x1001AAF4) and the stock UI is back.
 * Long press (APP_LONG_FRAMES, ~1.5 s) while the app is on: the stock UI gets the screen back at once.
 * App RAM: 256 B at 0x20007EC0 (above the patch state; still power-up noise on the live ring =
 * never written by the stock code). */
#if PATCH_STAGE >= 4
#define LR_API static __attribute__((unused))
#include "../app/libring.h"
#define STOCK_DISPLAY        ((fn_void_t)0x1001A661u)
#define STOCK_LED_IDLE       ((fn_void_t)0x1001A259u)
typedef void (*fn_pin_set_t)(uint32_t pin, uint32_t level);
typedef void (*fn_pin_rel_t)(uint32_t pin, uint32_t a, uint32_t b);
typedef void (*fn_delay_t)(uint32_t n);
#define STOCK_PIN_SET        ((fn_pin_set_t)0x10016505u)
#define STOCK_PIN_REL        ((fn_pin_rel_t)0x10016361u)
#define STOCK_LED_DELAY      ((fn_delay_t)0x1001E27Du)
#define STOCK_LED_PINS       ((const uint8_t *)0x1002B6BFu)
#define RAM_DISP_FLAG        ((volatile uint8_t *)0x200021E0u)
#define RAM_PAGE             ((volatile uint8_t *)0x200021E3u)
#define RAM_UI_IDLE          ((volatile uint16_t *)0x200021F8u) /* 0x200021E0 + 0x18: UI idle ticks */
#define APP_IDLE_CAP         3u
#define APP_IDLE_CLOSE       0x7000u     /* far past any stock timeout */
#define APP_LONG_FRAMES      40u         /* ~1.5 s at ~27 frames/s */
#define APP_PRESS_WAIT       255u        /* press: ignore the button until released */
#define APP_PAUSE_FRAMES     810u        /* ~30 s without touch or tilt: pause (screen off, accel slow) */
#define APP_MOVE             650         /* accel change counted as activity: |dx|+|dy|+|dz| raw (~0.08 g) */
#define START_CALLS          200u        /* hold on the time page: app on after 200 display calls (~1.5 s), */
#define TIME_PAGE            1u          /* stock page id (0x200021E3) of the time/date page */
#define START_SECONDS        2u          /* or 2 s by the stock clock (1-2 s) */
#define RESET_SECONDS        10u         /* 10-11 s hold: reboot */
#define RAM_SECONDS          ((volatile uint32_t *)0x20002448u)   /* stock seconds counter (ticks 1/s) */
#define RAM_SCREEN_ON        ((volatile uint8_t *)0x200022E2u)  /* set by 0x10010D98 */
typedef void (*fn_press_t)(uint32_t kind);
#define STOCK_PRESS_EVENT    ((fn_press_t)0x1001D9A1u)  /* 0 short, 1 long (touch poll 0x10019768) */

/* on-time per grey level, stock units (brightness 3 = 20); first guess, to calibrate by camera */
static const uint8_t APP_ONTIME[16] = {0, 1, 2, 3, 4, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18, 20};

typedef struct {
    uint32_t magic;          /* +0  APP_MAGIC while on */
    uint32_t frame;          /* +4 */
    uint8_t  started;        /* +8  app_setup() done */
    uint8_t  cell;           /* +9  next cell to scan */
    uint8_t  closing;        /* +10 app off: blank until the stock timeout turns the screen off */
    uint8_t  ink;            /* +11 lr_ink level */
    uint8_t  press;          /* +12 frames the button has been held */
    uint8_t  anim[2];        /* +13 lr_anim: frame index, frames left */
    uint8_t  wake;           /* +15 app on: wake the screen from the main loop */
    uint8_t  screen[88];     /* +16 grey levels 0..15, 2 dots/byte, dot i = y * LR_W + x in byte i/2,
                              *      low nibble first (= the 4-bit animation frame format) */
    int16_t  acc[3];         /* +104 latest accelerometer sample (raw), while the app is on */
    uint8_t  acc_n;          /* +110 samples received (wraps) */
    uint8_t  hold0;          /* +111 main loop: 0x80 | stock seconds & 0x7F when the button went down, 0 = up */
    uint8_t  vars[LR_VARS_SIZE];  /* +112 (136) */
    union {                  /* +248 (8) */
        struct { int16_t ref[3]; uint16_t idle; } on;   /* app on: accel at the last activity, frames since */
        struct { uint8_t len, page0, t0, pad[5]; } off;   /* app off: press length (display calls, sat 255),
                                  *  page when it began, stock seconds (low byte) when it began */
    } u;
} app_state_t;
_Static_assert(sizeof(app_state_t) == 256u, "app state is 256 bytes");
_Static_assert(offsetof(app_state_t, closing) == APP_OFF_CLOSING && offsetof(app_state_t, acc) == APP_OFF_ACC
               && offsetof(app_state_t, acc_n) == APP_OFF_ACC_N, "app state offsets (patch_acc_on_batch)");

static inline app_state_t *app_state(void) { return (app_state_t *)APP_ADDR; }

uint32_t lr_frame(void) { return app_state()->frame; }
void *lr_vars(void) { return app_state()->vars; }
uint8_t *lr_screen4(void) { return app_state()->screen; }
int lr_mirrored(void) { return *RAM_DISP_FLAG == 0u && *RAM_PAGE != 0x19u; }
int lr_accel(int *x, int *y, int *z) {
    app_state_t *a = app_state();
    if (!a->acc_n)
        return 0;
    uint32_t pm = irq_lock();
    *x = a->acc[0];
    *y = a->acc[1];
    *z = a->acc[2];
    irq_unlock(pm);
    return a->acc_n;
}
uint8_t *lr_ink_ptr(void) { return &app_state()->ink; }
uint8_t *lr_anim_state(void) { return app_state()->anim; }
int lr_button(void) { return (int)patch_touch_read(BTN_GPIO); }
uint16_t lr_battery_mv(void) { return *RAM_BATT_MV; }

/* Cortex-M0 has no divide: the compiler calls these for / and % in app code. */
__attribute__((used)) uint64_t __aeabi_uidivmod(uint32_t n, uint32_t d) {
    uint32_t q = 0u, r = 0u;
    if (d == 0u)
        return 0u;
    for (int b = 31; b >= 0; b--) {
        r = (r << 1) | (n >> b & 1u);
        if (r >= d) {
            r -= d;
            q |= 1u << b;
        }
    }
    return (uint64_t)r << 32 | q;           /* r0 = quotient, r1 = remainder */
}
__attribute__((used)) uint32_t __aeabi_uidiv(uint32_t n, uint32_t d) {
    return (uint32_t)__aeabi_uidivmod(n, d);
}
__attribute__((used)) int64_t __aeabi_idivmod(int32_t n, int32_t d) {
    uint32_t un = n < 0 ? 0u - (uint32_t)n : (uint32_t)n, ud = d < 0 ? 0u - (uint32_t)d : (uint32_t)d;
    uint64_t qr = __aeabi_uidivmod(un, ud);
    uint32_t q = (uint32_t)qr, r = (uint32_t)(qr >> 32);
    if ((n < 0) != (d < 0))
        q = 0u - q;
    if (n < 0)
        r = 0u - r;
    return (int64_t)((uint64_t)r << 32 | q);
}
__attribute__((used)) int32_t __aeabi_idiv(int32_t n, int32_t d) {
    return (int32_t)(uint32_t)__aeabi_idivmod(n, d);
}

#include "../app/libring.c"
#ifndef APP_MAIN
#define APP_MAIN "../app/main.c"
#endif
#include APP_MAIN

static void app_set(uint32_t on) {          /* on: 1 app on, 0 app off (screen off), 2 reset */
    app_state_t *a = app_state();
    if (on == 2u) {
        a->magic = 0u;
        a->u.off.len = a->u.off.page0 = 0u;
        return;
    }
    if (!on) {
        if (a->magic == APP_MAGIC && !a->closing) {
            a->closing = 1u;
            *RAM_UI_IDLE = APP_IDLE_CLOSE;
        }
        return;
    }
    uint8_t *p = (uint8_t *)a;
    uint8_t h = a->hold0;                       /* a hold in progress keeps counting (reboot) */
    for (uint32_t i = 4u; i < sizeof(app_state_t); i++)
        p[i] = 0u;
    a->hold0 = h;
    a->ink = LR_MAX;
    a->wake = 1u;
    a->magic = APP_MAGIC;
}

/* App on while the screen is off: the display IRQ does not run. From the main loop (the context of
 * the stock touch poll), send the stock press event 0x1001D9A0(1) = long press: from screen off it
 * wakes the UI (0x10010D30) or turns the screen on (0x1001FB04), as a real long press does. */
static void app_main_step(void) {
    app_state_t *a = app_state();
    /* ~10 s hold = reboot, from the main loop (the display hook stops when the stock turns the
     * screen off during a hold); stock seconds counter, 1 s resolution: 10-11 s */
    if (patch_touch_read(BTN_GPIO) == 0u) {
        a->hold0 = 0u;
    } else {
        uint8_t now = (uint8_t)(*RAM_SECONDS & 0x7Fu);
        if (a->hold0 == 0u) {
            a->hold0 = (uint8_t)(0x80u | now);
        } else if ((((uint32_t)now - a->hold0) & 0x7Fu) >= RESET_SECONDS) {
            a->hold0 = 0u;
            sys_reset();
        }
    }
    if (a->magic == APP_MAGIC && a->wake) {
        a->wake = 0u;
        if (*RAM_SCREEN_ON == 0u)
            STOCK_PRESS_EVENT(1u);
    }
}

static void app_led(uint32_t cell, uint32_t row, uint32_t col, uint32_t t) {
    uint32_t i = (*RAM_DISP_FLAG == 0u && *RAM_PAGE != 0x19u)
                 ? (4u - cell) * 70u + (6u - row) * 10u + (4u - col) * 2u     /* stock: mirrored */
                 : cell * 70u + row * 10u + col * 2u;
    uint32_t an = STOCK_LED_PINS[i], ca = STOCK_LED_PINS[i + 1u];
    STOCK_PIN_SET(an, 1u);
    STOCK_PIN_SET(ca, 0u);
    STOCK_LED_DELAY(t);
    STOCK_PIN_SET(ca, 1u);
    STOCK_PIN_REL(an, 1u, 0u);
    STOCK_PIN_REL(ca, 1u, 0u);
}

static __attribute__((noinline)) void app_scan(app_state_t *a) {   /* plain .text: may sit in sector 47 */
    uint32_t c = a->cell;
    if (!a->started) {
        a->started = 1u;
        app_setup();
    }
    if (c == 0u) {
        a->frame++;
        int btn = lr_button();
        if (a->press == APP_PRESS_WAIT) {       /* resumed by a long press: wait for its release */
            if (!btn)
                a->press = 0u;
        } else if (btn) {
            if (++a->press >= APP_LONG_FRAMES) {
                a->magic = 0u;                  /* long press: stock UI back at once */
                a->u.off.len = 255u;            /* still held: can't start the app again */
                a->u.off.page0 = 0u;
                a->u.off.t0 = 0u;
                STOCK_LED_IDLE();
                return;
            }
        } else {
            a->press = 0u;
        }
        int x, y, z, moved = 0;                 /* activity: touch or tilt; none for ~30 s = pause */
        if (lr_accel(&x, &y, &z)) {
            int d = (x - a->u.on.ref[0] < 0 ? a->u.on.ref[0] - x : x - a->u.on.ref[0])
                  + (y - a->u.on.ref[1] < 0 ? a->u.on.ref[1] - y : y - a->u.on.ref[1])
                  + (z - a->u.on.ref[2] < 0 ? a->u.on.ref[2] - z : z - a->u.on.ref[2]);
            if (d > APP_MOVE) {
                moved = 1;
                a->u.on.ref[0] = (int16_t)x;
                a->u.on.ref[1] = (int16_t)y;
                a->u.on.ref[2] = (int16_t)z;
            }
        }
        if (btn || moved) {
            a->u.on.idle = 0u;
        } else if (++a->u.on.idle >= APP_PAUSE_FRAMES) {
            a->u.on.idle = 0u;
            a->closing = 2u;                    /* paused: blank, the stock timeout turns the screen off */
            *RAM_UI_IDLE = APP_IDLE_CLOSE;
            STOCK_LED_IDLE();
            return;
        }
        app_loop();
    }
    if (*RAM_UI_IDLE > APP_IDLE_CAP)
        *RAM_UI_IDLE = APP_IDLE_CAP;            /* stock screen timeout held off */
    STOCK_LED_IDLE();
    for (uint32_t col = 0u; col < 5u; col++)
        for (uint32_t row = 0u; row < LR_H; row++) {
            uint32_t i = row * LR_W + c * 5u + col;
            uint32_t v = a->screen[i >> 1] >> ((i & 1u) * 4u) & 15u;
            if (v)
                app_led(c, row, col, APP_ONTIME[v]);
        }
    a->cell = (uint8_t)(c + 1u >= 5u ? 0u : c + 1u);
}

/* App off, screen on (stock UI), counted in display calls (~133/s, the hook doesn't run with the
 * screen off: a hold from screen off counts from the wake):
 * - a press that began on the stock time page (page 1) and is held ~1.5 s turns the app on;
 * - a hold of ~10 s reboots the ring (the stock has no reset on a long hold). */
SEC46_USED void sys_reset(void) {
    __asm__ volatile("dsb" ::: "memory");
    *(volatile uint32_t *)0xE000ED0Cu = 0x05FA0004u;   /* AIRCR SYSRESETREQ */
    __asm__ volatile("dsb" ::: "memory");
    while (*(volatile uint32_t *)0xE000ED00u != 0u) {   /* CPUID, never 0: waits for the reset (a */
    }                                                   /* plain for(;;) lets clang drop the code after the call) */
}

SEC46_NOINLINE static void off_detect(app_state_t *a) {   /* always-on part */
    if (patch_touch_read(BTN_GPIO) == 0u) {   /* not lr_button: app code may sit in sector 47 */
        a->u.off.len = 0u;
        return;
    }
    uint8_t now = (uint8_t)*RAM_SECONDS;
    if (a->u.off.len == 0u) {                   /* press start */
        a->u.off.page0 = *RAM_PAGE;
        a->u.off.t0 = now;
    }
    uint8_t held = (uint8_t)(now - a->u.off.t0);   /* whole seconds (display call rates vary: 19-130/s) */
    if (a->u.off.len < 255u) {
        a->u.off.len++;
        if (a->u.off.page0 == TIME_PAGE && (a->u.off.len >= START_CALLS || held >= START_SECONDS)) {
            app_set(1u);
            a->press = APP_PRESS_WAIT;          /* the same hold must not exit the app again */
        }
    }
}

SEC46_USED
void patch_display(void) {
    app_state_t *a = app_state();
    if (a->magic == APP_MAGIC && a->closing) {
        if (*RAM_UI_IDLE >= APP_IDLE_CLOSE) {
            STOCK_LED_IDLE();               /* blank until the stock timeout stops the display */
            return;
        }
        if (a->closing == 2u) {             /* paused, screen on again (long press): the app resumes */
            a->closing = 0u;
            a->press = APP_PRESS_WAIT;      /* the waking press may still be held */
            a->u.on.idle = 0u;
        } else {
            a->magic = 0u;                  /* off, screen on again (count reset): stock UI */
            a->u.off.len = a->u.off.page0 = 0u;
        }
    }
    if (a->magic != APP_MAGIC) {
        off_detect(a);
        if (a->magic != APP_MAGIC)
            STOCK_DISPLAY();
        return;
    }
    app_scan(a);
}

/* HOOK_DISPLAY (SR16 0x10020F8A), replacing `bl display_refresh()` in the display timer interrupt */
TRAMPOLINE
void trampoline_display(void) {
    __asm__ volatile(
        "push  {r4, lr}\n"
        "bl    patch_display\n"
        "pop   {r4, pc}\n"
    );
}
#else
static inline void app_set(uint32_t on) { (void)on; }
static inline void app_main_step(void) {}
#endif
