// The display LEDs as light sensors (experiment): see led_sense.h

#include "led_sense.h"

#include <string.h>

#include "datasheet.h"
#include "arch.h"
#include "arch_api.h"
#include "gpio.h"
#include "timer0.h"
#include "lld_evt.h"
#include "user_custs1_impl.h"
#include "adc.h"
#include "ppg/HX3918.h"

typedef struct {
    GPIO_PORT port;
    GPIO_PIN pin;
} sense_pin_t;

// Same pins as leds.c (keep in sync): segment pins (anodes), bit i of a segment mask
static const sense_pin_t segment_pins[7] = {
    {GPIO_PORT_2, GPIO_PIN_1}, {GPIO_PORT_1, GPIO_PIN_3}, {GPIO_PORT_2, GPIO_PIN_0},
    {GPIO_PORT_1, GPIO_PIN_2}, {GPIO_PORT_1, GPIO_PIN_0}, {GPIO_PORT_1, GPIO_PIN_1},
    {GPIO_PORT_0, GPIO_PIN_2},
};
// Line pins (cathodes): lines 0-4 = digits (0 leftmost), 5 = indicators
static const sense_pin_t line_pins[6] = {
    {GPIO_PORT_2, GPIO_PIN_8}, {GPIO_PORT_2, GPIO_PIN_7}, {GPIO_PORT_2, GPIO_PIN_6},
    {GPIO_PORT_2, GPIO_PIN_5}, {GPIO_PORT_2, GPIO_PIN_2}, {GPIO_PORT_2, GPIO_PIN_9},
};

#define CHARGE_US     10          // reverse bias before floating the pins
#define FINE_US       100         // tight loop right after the float
#define SENSE_TICK    10          // timer0 counts while sensing: 10 x 5 us = 50 us
#define NO_CHANGE     0xFFFFFFFFu
#define SYSTICK_MASK  0xFFFFFFu   // 24-bit down counter, 1 MHz: wraps after 16.7 s

enum { MODE_OFF, MODE_SENSE, MODE_EMIT, MODE_PROBE, MODE_CAPTURE };
enum { ST_IDLE, ST_START, ST_FLOATING, ST_DONE };
enum { KIND_LINES, KIND_SEGMENTS };

static uint8_t mode = MODE_OFF;
static uint16_t cap_n, cap_target; // fast PPG capture (see capture_start())
static void capture_poll(void);
static volatile uint8_t state = ST_IDLE;

static uint8_t what;              // bit 0 lines, bit 1 segments
static uint8_t kind;              // what the current measurement senses
static uint32_t period;           // between measurement starts, 625 us units
static uint32_t max_us;           // give up after
static uint32_t last_start;       // lld_evt_time_get() of the last start
static uint8_t seq;
static uint16_t display_tick;     // TIMER0_ON_REG of the display, restored at stop

// Measurement (written by the timer0 interrupt while ST_FLOATING)
static uint32_t t_float;          // SysTick value when the pins floated
static uint8_t pending;           // bit i: pin i not changed yet
static uint32_t times[7];

static uint32_t systick_elapsed(void)
{
    return (t_float - SysTick->VAL) & SYSTICK_MASK;
}

static void systick_free_run(bool enable)
{
    SysTick->CTRL = 0;
    if (enable) {
        SysTick->LOAD = SYSTICK_MASK;
        SysTick->VAL = 0;
        SysTick->CTRL = SysTick_CTRL_ENABLE_Msk; // reference clock (1 MHz), no interrupt
    }
}

// All LEDs reverse-biased: segments low, lines high (outputs)
static void pins_reverse_bias(void)
{
    for (int i = 0; i < 7; i++) {
        GPIO_ConfigurePin(segment_pins[i].port, segment_pins[i].pin, OUTPUT, PID_GPIO, false);
    }
    for (int i = 0; i < 6; i++) {
        GPIO_ConfigurePin(line_pins[i].port, line_pins[i].pin, OUTPUT, PID_GPIO, true);
    }
}

// As LED_Pin_Config(false): off
static void pins_release(void)
{
    for (int i = 0; i < 7; i++) {
        GPIO_ConfigurePin(segment_pins[i].port, segment_pins[i].pin, INPUT_PULLDOWN, PID_GPIO, false);
    }
    for (int i = 0; i < 6; i++) {
        GPIO_ConfigurePin(line_pins[i].port, line_pins[i].pin, INPUT_PULLDOWN, PID_GPIO, true);
    }
}

// Pins that changed since the float: lines fall to 0, segments rise to 1
static void check_pins(uint32_t elapsed)
{
    // indexed by GPIO_PORT_0..2 (0..2)
    uint16_t data[3] = {GetWord16(P0_DATA_REG), GetWord16(P1_DATA_REG), GetWord16(P2_DATA_REG)};
    const sense_pin_t *pins = kind == KIND_LINES ? line_pins : segment_pins;
    uint8_t n = kind == KIND_LINES ? 6 : 7;
    uint16_t changed_level = kind == KIND_LINES ? 0 : 1;
    for (uint8_t i = 0; i < n; i++) {
        if ((pending & (1 << i)) && ((data[pins[i].port] >> pins[i].pin) & 1) == changed_level) {
            times[i] = elapsed;
            pending &= ~(1 << i);
        }
    }
}

static void measurement_start(void)
{
    const sense_pin_t *pins = kind == KIND_LINES ? line_pins : segment_pins;
    uint8_t n = kind == KIND_LINES ? 6 : 7;

    pins_reverse_bias();
    arch_asm_delay_us(CHARGE_US);
    for (uint8_t i = 0; i < n; i++) {
        GPIO_ConfigurePin(pins[i].port, pins[i].pin, INPUT, PID_GPIO, false); // no pull
        times[i] = NO_CHANGE;
    }
    t_float = SysTick->VAL;
    pending = (1 << n) - 1;

    // bright light: the pins may change within microseconds
    uint32_t elapsed;
    do {
        elapsed = systick_elapsed();
        check_pins(elapsed);
    } while (pending && elapsed < FINE_US);
}

bool led_sense_timer_isr(void)
{
    if (mode == MODE_OFF) {
        return false;
    }
    if (state == ST_START) {
        measurement_start();
        state = ST_FLOATING;
    }
    if (state == ST_FLOATING) {
        uint32_t elapsed = systick_elapsed();
        check_pins(elapsed);
        if (!pending || elapsed >= max_us) {
            pins_reverse_bias(); // rest (and charge for the next measurement)
            state = ST_DONE;
        }
    }
    return true;
}

void led_sense_poll(void)
{
    if (mode == MODE_CAPTURE) {
        capture_poll();
        return;
    }
    if (mode != MODE_SENSE) {
        return;
    }
    if (state == ST_DONE) {
        uint8_t n = kind == KIND_LINES ? 6 : 7;
        uint8_t packet[4 + 4 * 7] = {LED_SENSE_CMD, seq++, kind, n};
        for (uint8_t i = 0; i < n; i++) {
            packet[4 + 4 * i] = times[i] & 0xFF;
            packet[5 + 4 * i] = (times[i] >> 8) & 0xFF;
            packet[6 + 4 * i] = (times[i] >> 16) & 0xFF;
            packet[7 + 4 * i] = times[i] >> 24;
        }
        notify_ppg_data(packet, 4 + 4 * n);
        if (what == 3) {
            kind = kind == KIND_LINES ? KIND_SEGMENTS : KIND_LINES;
        }
        state = ST_IDLE;
    }
    if (state == ST_IDLE) {
        uint32_t now = lld_evt_time_get();
        if (((now - last_start) & 0x07FFFFFF) >= period) {
            last_start = now;
            state = ST_START; // the next timer0 interrupt measures
        }
    }
}

bool led_sense_active(void)
{
    return mode != MODE_OFF;
}

void led_sense_stop(void)
{
    if (mode == MODE_OFF) {
        return;
    }
    if (mode == MODE_SENSE) {
        timer0_disable_irq();
        timer0_stop();
        timer0_set_pwm_on_counter(display_tick);
    }
    if (mode == MODE_CAPTURE && cap_n < cap_target) {
        ppg_stop();
    }
    mode = MODE_OFF;
    state = ST_IDLE;
    systick_free_run(false);
    pins_release();
    arch_restore_sleep_mode();
}

// Voltage of segment pin 6 (P0_2, an ADC input), raw 10 bits, 3.6 V full scale
static uint16_t p02_adc(GPIO_PUPD pull)
{
    GPIO_ConfigurePin(GPIO_PORT_0, GPIO_PIN_2, pull, PID_ADC, false);
    adc_config_t cfg = { .mode = ADC_INPUT_MODE_SINGLE_ENDED, .sign = false, .attn = true };
    adc_init(&cfg);
    adc_set_se_input(ADC_INPUT_SE_P0_2);
    uint16_t v = (uint16_t)adc_get_sample();
    adc_disable();
    GPIO_ConfigurePin(GPIO_PORT_0, GPIO_PIN_2, pull, PID_GPIO, false);
    return v;
}

// Pin probe (diagnostic): pin idx (0-5 lines, 6-12 segments) driven to `level`, then
// floated; time until it reads the other level. The other 12 pins: 0 floating,
// 1 reverse-bias levels (segments low, lines high), 2 all low, 3 all high.
// Level 2 / 3: instead, the pin with the internal pull-up / pull-down for 1 ms: time =
// the level read (0/1), and the P0_2 voltage with that pull (pin 12 = P0_2).
// Notification [0xF3, 0x83, idx, level, others, time (u32 us), P0_2 ADC (u16)]
static void probe(uint8_t idx, uint8_t level, uint8_t others, uint8_t max_ms)
{
    const sense_pin_t *p = idx < 6 ? &line_pins[idx] : &segment_pins[idx - 6];
    for (uint8_t i = 0; i < 13; i++) {
        const sense_pin_t *q = i < 6 ? &line_pins[i] : &segment_pins[i - 6];
        if (q == p) {
            continue;
        }
        if (others == 0) {
            GPIO_ConfigurePin(q->port, q->pin, INPUT, PID_GPIO, false);
        } else {
            bool high = others == 1 ? i < 6 : others == 3;
            GPIO_ConfigurePin(q->port, q->pin, OUTPUT, PID_GPIO, high);
        }
    }
    if (level >= 2) {
        GPIO_PUPD pull = level == 2 ? INPUT_PULLUP : INPUT_PULLDOWN;
        GPIO_ConfigurePin(p->port, p->pin, pull, PID_GPIO, false);
        arch_asm_delay_us(1000);
        uint32_t t = GPIO_GetPinStatus(p->port, p->pin);
        uint16_t adc = p02_adc(idx == 12 ? pull : INPUT);
        uint8_t r[11] = {LED_SENSE_CMD, 0x83, idx, level, others, t, 0, 0, 0, adc & 0xFF, adc >> 8};
        notify_ppg_data(r, sizeof(r));
        return;
    }
    GPIO_ConfigurePin(p->port, p->pin, OUTPUT, PID_GPIO, level);
    arch_asm_delay_us(CHARGE_US);
    GPIO_ConfigurePin(p->port, p->pin, INPUT, PID_GPIO, false);
    t_float = SysTick->VAL;
    uint32_t t = NO_CHANGE, max = (uint32_t)max_ms * 1000, elapsed;
    do {
        elapsed = systick_elapsed();
        if (GPIO_GetPinStatus(p->port, p->pin) != (bool)level) {
            t = elapsed;
            break;
        }
    } while (elapsed < max);
    uint16_t adc = p02_adc(INPUT);
    uint8_t r[11] = {LED_SENSE_CMD, 0x83, idx, level, others,
                     t & 0xFF, (t >> 8) & 0xFF, (t >> 16) & 0xFF, t >> 24, adc & 0xFF, adc >> 8};
    notify_ppg_data(r, sizeof(r));
}

// ---- Segment D (P0_2) light reading ([F3 4 lines segs attn_off n]) ----
// Lines: bit i of `lines` = line i high (its segment-D LED reverse-biased), else low.
// Segments 0-5: low, or high when segs = 1 (only with all lines high: no LED lit).
// P0_2: driven low 10 us, floated 1 ms (the photocurrent charges it against the
// pin's leak), then n ADC samples summed (attenuation off: 0-1.2 V, 1.17 mV/count).
// Notification [F3 84 lines segs attn_off n sum(u32)]
static void seg_d_read(uint8_t lines, uint8_t segs, uint8_t attn_off, uint8_t n)
{
    for (uint8_t i = 0; i < 6; i++) {
        GPIO_ConfigurePin(line_pins[i].port, line_pins[i].pin, OUTPUT, PID_GPIO, (lines >> i) & 1);
    }
    for (uint8_t i = 0; i < 6; i++) {
        GPIO_ConfigurePin(segment_pins[i].port, segment_pins[i].pin, OUTPUT, PID_GPIO, segs != 0);
    }
    GPIO_ConfigurePin(GPIO_PORT_0, GPIO_PIN_2, OUTPUT, PID_GPIO, false);
    arch_asm_delay_us(CHARGE_US);
    GPIO_ConfigurePin(GPIO_PORT_0, GPIO_PIN_2, INPUT, PID_ADC, false);
    arch_asm_delay_us(1000);
    adc_config_t cfg = { .mode = ADC_INPUT_MODE_SINGLE_ENDED, .sign = false, .attn = !attn_off };
    adc_init(&cfg);
    adc_set_se_input(ADC_INPUT_SE_P0_2);
    uint32_t sum = 0;
    for (uint8_t k = 0; k < n; k++) {
        sum += (uint16_t)adc_get_sample();
    }
    adc_disable();
    GPIO_ConfigurePin(GPIO_PORT_0, GPIO_PIN_2, OUTPUT, PID_GPIO, false);
    uint8_t r[10] = {LED_SENSE_CMD, 0x84, lines, segs, attn_off, n,
                     sum & 0xFF, (sum >> 8) & 0xFF, (sum >> 16) & 0xFF, sum >> 24};
    notify_ppg_data(r, sizeof(r));
}

// ---- Fast capture of the PPG sensor's dark phase ([F3 5 period(2) osr ontime n/64]) ----
// The HX3918 with its LEDs off, only phase 0 (ambient light): period = 32000 / Hz
// (its ~32 kHz clock), osr = OSR code of phase 0 (0x17 bits 1:0), ontime = 0x1c.
// The FIFO (64 samples) is read every 10 ms (led_sense_poll()), up to CAP_MAX samples
// in RAM, then sent: [F3 85 index(u16) 25 raw samples x 3 bytes] per chunk, then the
// summary [F3 86 n(u16) rated(u16) slots(u32) overflows max_count]: `rated` samples
// arrived in `slots` x 625 us (the measured rate). [F3 6 index(u16)]: send a chunk again.
#define CAP_MAX       1024
#define CAP_PER_CHUNK 25
#define CAP_SEND_TICKS 4  // 40 ms between notifications
static uint8_t cap_buf[CAP_MAX * 3];
static uint16_t cap_sent, cap_rated;
static uint32_t cap_t0, cap_t1;
static uint8_t cap_overflows, cap_max_count;
static bool cap_first, cap_timed;

static void capture_send_chunk(uint16_t index)
{
    uint16_t first = index * CAP_PER_CHUNK;
    if (first >= cap_n) {
        return;
    }
    uint16_t k = cap_n - first > CAP_PER_CHUNK ? CAP_PER_CHUNK : cap_n - first;
    uint8_t r[4 + 3 * CAP_PER_CHUNK] = {LED_SENSE_CMD, 0x85, index & 0xFF, index >> 8};
    memcpy(&r[4], &cap_buf[3 * first], 3 * k);
    notify_ppg_data(r, 4 + 3 * k);
}

static bool capture_start(uint16_t period, uint8_t osr, uint8_t ontime, uint16_t n)
{
    if (!ppg_start()) { // wake-up + the stock heart-rate setup
        return false;
    }
    hx3918_write_reg(0x16, 0x00);            // phases off while reconfiguring
    hx3918_write_reg(0x23, 0x00);            // no LED, no offset DAC
    hx3918_write_reg(0x2a, 0x00);
    hx3918_write_reg(0x2b, 0x00);
    hx3918_write_reg(0x17, osr & 3);
    hx3918_write_reg(0x1c, ontime);
    hx3918_write_reg(0x18, period & 0xFF);
    hx3918_write_reg(0x19, period >> 8);
    hx3918_write_reg(HX3918_REG_FIFO_CTRL, 0x00);
    arch_asm_delay_us(5000);
    hx3918_write_reg(HX3918_REG_FIFO_CTRL, 0x80); // raw phases
    hx3918_write_reg(0x16, 0x01);            // phase 0 only
    cap_n = cap_sent = cap_rated = 0;
    cap_target = n;
    cap_overflows = cap_max_count = 0;
    cap_first = true;
    cap_timed = false;
    return true;
}

static void capture_poll(void)
{
    if (cap_n < cap_target) {
        uint8_t count = 0;
        if (!hx3918_read_regs(HX3918_REG_FIFO_COUNT, &count, 1)) {
            return;
        }
        if (count > cap_max_count) {
            cap_max_count = count;
        }
        if (count >= HX3918_FIFO_DEPTH) {
            cap_overflows++;
        }
        if (count < 2) {
            return;
        }
        uint8_t k = count - 1; // leave one, as ppg_read()
        if (cap_first) {       // the first sample after a FIFO reset is dropped
            uint8_t dummy[3];
            hx3918_read_regs(HX3918_REG_FIFO_DATA, dummy, 3);
            cap_first = false;
            if (--k == 0) {
                return;
            }
        }
        if (k > cap_target - cap_n) {
            k = cap_target - cap_n;
        }
        if (!hx3918_read_regs(HX3918_REG_FIFO_DATA, &cap_buf[3 * cap_n], 3 * k)) {
            return;
        }
        uint32_t now = lld_evt_time_get();
        if (!cap_timed) {      // rate: samples that arrived after this first read
            cap_t0 = now;
            cap_timed = true;
        } else {
            cap_rated += k;
            cap_t1 = now;
        }
        cap_n += k;
        if (cap_n >= cap_target) {
            ppg_stop();
        }
        return;
    }
    // Paced: one notification per CAP_SEND_TICKS x 10 ms. Without flow control, they
    // pile up in the kernel heap when the link is slow (e.g. a second ring streaming on
    // the same central): the ring crashed and disconnected
    static uint8_t send_wait;
    if (send_wait) {
        send_wait--;
        return;
    }
    send_wait = CAP_SEND_TICKS - 1;
    uint16_t chunks = (cap_n + CAP_PER_CHUNK - 1) / CAP_PER_CHUNK;
    if (cap_sent < chunks) {
        capture_send_chunk(cap_sent++);
    } else if (cap_sent == chunks) {
        uint32_t slots = (cap_t1 - cap_t0) & 0x07FFFFFF;
        uint8_t r[12] = {LED_SENSE_CMD, 0x86, cap_n & 0xFF, cap_n >> 8, cap_rated & 0xFF,
                         cap_rated >> 8, slots & 0xFF, (slots >> 8) & 0xFF,
                         (slots >> 16) & 0xFF, slots >> 24, cap_overflows, cap_max_count};
        notify_ppg_data(r, sizeof(r));
        cap_sent++;
    }
}

bool led_sense_command(const uint8_t *value, uint16_t len)
{
    if (len < 2 || value[0] != LED_SENSE_CMD) {
        return led_sense_active();
    }
    if (len == 4 && value[1] == 6 && mode == MODE_CAPTURE && cap_n >= cap_target) {
        capture_send_chunk(value[2] | (value[3] << 8));
        return true;
    }
    led_sense_stop();

    if (len == 6 && value[1] == 4 && value[2] < 0x40 && value[3] <= 1
        && (value[3] == 0 || value[2] == 0x3F) && value[5] > 0) {
        arch_force_active_mode();
        mode = MODE_PROBE;
        seg_d_read(value[2], value[3], value[4], value[5]);
        return true;
    }
    if (len == 7 && value[1] == 5) {
        uint16_t period = value[2] | (value[3] << 8);
        uint16_t n = (uint16_t)value[6] * 64;
        if (period >= 4 && n > 0 && n <= CAP_MAX) {
            arch_force_active_mode();
            if (capture_start(period, value[4], value[5], n)) {
                mode = MODE_CAPTURE;
                return true;
            }
            arch_restore_sleep_mode();
            return false;
        }
    }

    if (len == 6 && value[1] == 3 && value[2] < 13 && value[4] < 4 && value[5] <= 50) {
        // probe (blocks the main loop for at most max_ms <= 50 ms); the pins stay as
        // left until the next command
        arch_force_active_mode();
        mode = MODE_PROBE;
        systick_free_run(true);
        probe(value[2], value[3] > 3 ? 1 : value[3], value[4], value[5]);
        return true;
    }

    if (len == 5 && value[1] == 1 && (value[2] & 3)) {
        what = value[2] & 3;
        kind = (what & 1) ? KIND_LINES : KIND_SEGMENTS;
        period = (uint32_t)value[3] * 16; // 10 ms = 16 x 625 us
        max_us = (value[4] ? value[4] : 10) * 100000u;
        seq = 0;

        arch_force_active_mode(); // SysTick and timer0 stop in sleep
        mode = MODE_SENSE;
        state = ST_IDLE;
        last_start = lld_evt_time_get() - period;
        systick_free_run(true);
        pins_reverse_bias();
        display_tick = GetWord16(TIMER0_ON_REG);
        timer0_set_pwm_on_counter(SENSE_TICK);
        timer0_enable_irq();
        timer0_start();
    } else if (len == 4 && value[1] == 2 && value[2] < 6) {
        // one line only: a segment pin never drives more than one LED (as the display)
        arch_force_active_mode();
        mode = MODE_EMIT;
        for (int i = 0; i < 7; i++) {
            GPIO_ConfigurePin(segment_pins[i].port, segment_pins[i].pin, OUTPUT, PID_GPIO,
                              (value[3] >> i) & 1);
        }
        for (int i = 0; i < 6; i++) {
            GPIO_ConfigurePin(line_pins[i].port, line_pins[i].pin, OUTPUT, PID_GPIO, i != value[2]);
        }
    }
    return led_sense_active();
}
