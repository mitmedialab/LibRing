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
 * The code shared with the SY01 is ../../shared/pixart/patch/core.c (SY01 port notes: SY01/patch/sy01_patch214.c).
 * This file sets the SR16 stock addresses and features, includes it, then adds the stage 4 app.
 */
#define RING_NAME_PREFIX     'L', 'i', 'b', 'R', 'i', 'n', 'g', '_', 'S', 'R', '1', '6', '_'
#define RING_PING_CHAR       '6'
#define HAS_TOUCH            1
#define HAS_APP              1
#define HAS_CONN_GATE        1
#define HAS_DIAG_EXTRA       1
#define DEBUG_VARIANTS       1

#define CONN_RETRY_DROPS     15u   /* accel samples dropped before asking the host again (SR16: 15,
                                    * 50 left Chrome on Linux slow ~5 s at the stream start) */
#define ACC_TICKS_FAST       655u        /* 20 ms @ 32768 Hz: ~1 sample per FIFO read, evenly spaced like
                                            * the SR08, with a 40 ms hole ~2/s (timer vs sensor clock).
                                            * 200 ms: bursts of 10 (jerky apps). 15 / 10 ms: the stock tick
                                            * work starves the main loop, the stream stops (live 2026-12-08) */

/* SR16 2.5.5 RAM and data (SY01 2.5.9 address in brackets) */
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

/* SR16 2.5.5 stock functions (SY01 2.5.9 address in brackets) */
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
#define STOCK_CHARGER_DETECT ((fn_ret_u32_t)0x1001F6DDu)      /* charger ADC: 0 none, 1/2 plugged */
#define STOCK_CONN_PARAM     ((fn_conn_param_t)0x1001EA1Du)    /* {min, max, latency, timeout}: L2CAP update request (as FUN_1000F214) */

/* trampoline ldr literals (callees: address | 1; ASM_ACC_CTX = RAM_ACC_CTX) */
#define ASM_BOOT_CALLEE      0x1001DAB5
#define ASM_LOOP_CALLEE      0x1000D235
#define ASM_DISC_CALLEE      0x1001FC25
#define ASM_CCCD_CALLEE      0x10020421
#define ASM_ACC_TICK_CALLEE  0x10005281
#define ASM_ACC_CTX          0x200025E0
#define ASM_HX_I2C_WRITE     0x100037A5
#define ASM_HX_I2C_READ      0x10003757
#define ASM_HX_TICK_CALLEE   0x100186D1

#include "../../shared/pixart/patch/core.c"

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
