#include "rwip_config.h"
#include "gattc_task.h"
#include "gapc_task.h"
#include "user_periph_setup.h"
#include "wkupct_quadec.h"
#include "app_easy_msg_utils.h"
#include "gpio.h"
#include "app_security.h"
#include "user_proxr.h"
#include "arch.h"
#include "arch_system.h" // get_rc16m_count()
#include "arch_api.h"
#include "lld_evt.h"
#include "app_task.h"
#include "app_proxr.h"

#include "timer0.h"
#include "timer0_2.h"
#if (BLE_SUOTA_RECEIVER)
#include "app_suotar.h"
#endif

#if defined (CFG_SPI_FLASH_ENABLE)
#include "spi_flash.h"
#endif

#include "arch_console.h"

#include "user_config.h"

#include "leds.h"

#include "./accelerometer/accelerometer.h"
#include "custs1_task.h"
#include "user_custs1_impl.h"

#include "fluid/fluid_5x25.h"
#include "ledsense/led_sense.h"
#include "ppg/HX3918.h"
#include "prox/proximity.h"

#include "battery.h"

#include "adc.h"
#include "nvds.h"
#include "co_math.h"
#include "spi.h"


#if defined(__IS_SDK6_COMPILER_GCC__) && !defined(__clang__)
#pragma message("Please note that SDK6 GCC support will be deprecated in the next SDK6 release")
#endif

static led_gpios theLedGpiosLow[] = {
        {GPIO_PORT_2, GPIO_PIN_1},
        {GPIO_PORT_1, GPIO_PIN_3},
        {GPIO_PORT_2, GPIO_PIN_0},
        {GPIO_PORT_1, GPIO_PIN_2},
        {GPIO_PORT_1, GPIO_PIN_0},
        {GPIO_PORT_1, GPIO_PIN_1},
        {GPIO_PORT_0, GPIO_PIN_2},
};

static led_gpios theLedGpiosHigh[] = {
        {GPIO_PORT_2, GPIO_PIN_8},
        {GPIO_PORT_2, GPIO_PIN_7},
        {GPIO_PORT_2, GPIO_PIN_6},
        {GPIO_PORT_2, GPIO_PIN_5},
        {GPIO_PORT_2, GPIO_PIN_2},
        {GPIO_PORT_2, GPIO_PIN_9},
};



uint8_t LED_Buffer[6] = {0x00,0x00,0x00,0x00,0x00,0x00};

// Persistent 5x25 fluid simulation state
static fluid_5x25_t g_fluid;

// Cache last converted accel reading for use from timer ISR/display code
static volatile accel_data_t g_last_accel_mg = {0,0,0};

uint32_t counter_time = 0;
uint8_t counter_ms = 0;
uint8_t current_line = 0;
uint32_t realUnix = 0;
uint32_t lastTime = 0;

uint32_t led_value = 0;

uint8_t LED_Display_state = 0;
uint32_t turnOnTime = 0;

uint8_t whoami_res = 0; 


accel_sensitivity_t sens; 

static timer_hnd main_timer_hnd = EASY_TIMER_INVALID_TIMER; 
static timer_hnd button_hold_timer_hnd = EASY_TIMER_INVALID_TIMER;
static timer_hnd fluid_timer_hnd = EASY_TIMER_INVALID_TIMER;

typedef enum {
    DEFAULT,
    ACCEL_INIT,
    // ACCEL_CONFIG, 
    // ACCEL_SENS, 
    // WHOAMI, 
    // DISP_INFO, 
    
    FLUID_MODE, 
    BATT_MODE, 
    BT_INIT, 
    BT_NOTIF, 
    NUM_STATES
} user_state_t;

uint8_t user_state = 0;
bool user_run = false;  

bool has_timer_started = false; 

// true while a BLE client is subscribed to accel notifications: stream at every
// main timer tick, whatever the button state (the display modes are independent)
static bool accel_streaming = false;

// true while a firmware update (SUOTA) is in progress: the display and the
// accelerometer are paused so that nothing can slow down or break the update
static bool suota_active = false;

// What the display shows, changed by a long press (button held 3 s):
// fluid -> ring ID -> off -> fluid...
typedef enum {
    DISPLAY_FLUID,   // fluid simulation (at boot)
    DISPLAY_RING_ID, // the 3 hex digits of the ring name (LibRing_SR08_XXX)
    DISPLAY_OFF,     // LEDs off, everything else runs (BLE, accelerometer)
} display_mode_t;
static display_mode_t display_mode = DISPLAY_FLUID;

// true once fluid_start_cb() has run: the display stays off during the first 5 s
static bool display_started = false;

// true while DISPLAY_OFF keeps the system awake (see display_next_mode())
static bool display_off_keeps_awake = false;

// Ring ID shown by DISPLAY_RING_ID, the same as in the BLE name (see ring_id())
static uint16_t g_ring_id = 0;

#define LONG_PRESS_TIME  300 // 3 s (10 ms units): change the display mode
#define RESET_PRESS_TIME 700 // 7 s more (10 s in total): reset the ring, if not worn
#define LIGHT_RECHECK_TIME 100 // 1 s: room light checked again while the button stays held

// Display on, unless off by choice or paused (boot delay, firmware update)
static bool display_wanted(void)
{
    return display_started && !suota_active && display_mode != DISPLAY_OFF;
}

// The 3 hex digits on the 3 rightmost digits (LED_Buffer[0] is the leftmost)
static void show_ring_id(void)
{
    memset(LED_Buffer, 0x00, sizeof(LED_Buffer));
    LED_Buffer[2] = LED_hex_digit(g_ring_id >> 8);
    LED_Buffer[3] = LED_hex_digit(g_ring_id >> 4);
    LED_Buffer[4] = LED_hex_digit(g_ring_id);
}

static void display_next_mode(void)
{
    switch (display_mode) {
    case DISPLAY_FLUID:
        display_mode = DISPLAY_RING_ID;
        show_ring_id(); // fluid_timer_cb() stops updating LED_Buffer
        break;
    case DISPLAY_RING_ID:
        display_mode = DISPLAY_OFF;
        // LED_GPIO_mode(0) also allows sleep, but the firmware always stays awake
        // with the display on (sleep loses the accelerometer setup, and this is
        // the tested setup): turn off the LEDs only
        if (!display_off_keeps_awake) {
            display_off_keeps_awake = true;
            arch_force_active_mode();
        }
        LED_GPIO_mode(0);
        break;
    default: // DISPLAY_OFF
        display_mode = DISPLAY_FLUID;
        if (display_wanted()) {
            LED_GPIO_mode(1);
        }
        if (display_off_keeps_awake) {
            display_off_keeps_awake = false;
            arch_restore_sleep_mode();
        }
        break;
    }
    arch_printf("Display mode: %d\r\n", display_mode);
}

// Display mode set by the client ([0xF4, mode], see user_ppg_config()): steps through
// the modes as the long press does
static void display_set_mode(display_mode_t mode)
{
    for (int i = 0; i < 3 && display_mode != mode; i++) {
        display_next_mode();
    }
}

// LED sensing (ledsense/led_sense.c): the display is off meanwhile, its mode restored after
static display_mode_t led_sense_saved_mode;

static void led_sense_cmd(const uint8_t *value, uint16_t len)
{
    // The results are notifications of the PPG characteristic, whose subscription
    // starts the PPG sensor: stop it (and its LED, which would light the display LEDs).
    // It stays off while sensing (user_ppg_streaming()).
    user_ppg_streaming(false);
    if (!led_sense_active()) {
        led_sense_saved_mode = display_mode;
        display_set_mode(DISPLAY_OFF); // before: LED_GPIO_mode() is ignored while active
        if (LED_Display_state) {
            // charge indicators with the display off (update_charging(), which lights
            // them again after)
            LED_GPIO_mode(0);
            if (display_off_keeps_awake) {
                arch_force_active_mode(); // LED_GPIO_mode(0) restored the sleep mode
            }
        }
    }
    if (!led_sense_command(value, len)) {
        display_set_mode(led_sense_saved_mode);
    }
}

static void led_sense_end(void)
{
    if (led_sense_active()) {
        led_sense_stop();
        display_set_mode(led_sense_saved_mode);
    }
}

static void light_check_start(void);

// Button held RESET_PRESS_TIME after the long press: reset the ring, if it isn't worn
// (light_check_start())
static void button_reset_timer_cb(void)
{
    button_hold_timer_hnd = EASY_TIMER_INVALID_TIMER;
    light_check_start();
}

// Button held LONG_PRESS_TIME: change the display mode (released before = no effect)
static void button_hold_timer_cb(void)
{
    if (led_sense_active()) {
        led_sense_end(); // the long press only stops the LED sensing
    } else {
        display_next_mode();
    }
    button_hold_timer_hnd = app_easy_timer(RESET_PRESS_TIME, button_reset_timer_cb);
}

void calcTime()
{
           uint32_t currentTime = lld_evt_time_get();
           if(currentTime == 0)
                   return;
           currentTime/=1000;
           if (currentTime < lastTime) {
               realUnix += (UINT32_MAX / 1000) + 1;
           }
           realUnix += (currentTime - lastTime);
           lastTime = currentTime;
}

void LED_GPIO_mode(uint8_t mode)
{
        arch_printf("LED_GPIO_mode: %i\r\n", mode);
        if (led_sense_active()) {
                return; // the LED pins belong to the LED sensing
        }
        if(mode == 1)
        {
                if(LED_Display_state != 1)
                {
                        LED_Display_state = 1;
                        calcTime();
                        turnOnTime = realUnix;
                        LED_Pin_Config(true);
                        // Here we enable the Timer
                        arch_force_active_mode();
                        timer0_enable_irq();
                        timer0_start();
                }
        } else {
                if(LED_Display_state != 0)
                {
                        LED_Display_state = 0;
                        LED_Pin_Config(false);
                        // Here we disable the Timer
                        timer0_disable_irq();
                        timer0_stop();
                        arch_restore_sleep_mode();
                }
        }
}

// Fluid simulation steps per 10 ms tick (fluid_timer_cb): 2 = 200 steps/s
#define FLUID_STEPS_PER_TICK 2

void refreshMenu()
{
        //LED_Buff_setInt(counter_time, LED_Buffer, 5);
        calcTime();
        /*LED_Buff_setInt((realUnix % 86400) / 3600, LED_Buffer, 2);
        LED_Buff_setInt((realUnix % 3600) / 60, &LED_Buffer[3], 2);
        if((counter_time%2)==0)
                LED_Buffer[2] = 0x48;*/

        // --- Fluid display ---
        // Step the simulation with explicit normalized forces in [0,1].
        if (user_state == FLUID_MODE) {
            // Use cached accel (converted to mg) populated by main_timer_cb
            accel_data_t a = g_last_accel_mg;

            // Map accelerometer X into left_0_1 using two observed calibration poses (mg):
            //   left=0 -> x ~= -700
            //   left=1 -> x ~= 1400
            // left_0_1 = clamp01((x - x_lo) / (x_hi - x_lo))
            const int16_t x_lo = -700;
            const int16_t x_hi =  1400;
            const float denom_x = (float)(x_hi - x_lo);
            float left_0_1 = 0.50f;
            if (denom_x != 0.0f) {
                left_0_1 = ((float)a.x - (float)x_lo) / denom_x;
            }
            if (left_0_1 < 0.0f) left_0_1 = 0.0f;
            if (left_0_1 > 1.0f) left_0_1 = 1.0f;

            // Map accelerometer Z into down_0_1 using two observed calibration poses (mg):
            //   down=1 -> z ~= -560
            //   down=0 -> z ~= 1268
            // down_0_1 = clamp01((z_hi - z) / (z_hi - z_lo))
            const int16_t z_lo = -1400;
            const int16_t z_hi =  1400;
            const float denom_z = (float)(z_hi - z_lo);
            float down_0_1 = 0.50f;
            if (denom_z != 0.0f) {
                down_0_1 = ((float)z_hi - (float)a.z) / denom_z;
            }
            if (down_0_1 < 0.0f) down_0_1 = 0.0f;
            if (down_0_1 > 1.0f) down_0_1 = 1.0f;

            for (int i = 0; i < FLUID_STEPS_PER_TICK; i++) {
                fluid_5x25_step(&g_fluid, left_0_1, down_0_1);
            }

            // LED driver expects 5 segment bytes.
            fluid_5x25_to_segments(&g_fluid, LED_Buffer);

            // Keep the 6th byte unused/zero.
            LED_Buffer[5] = 0x00;
        } else {
            LED_Buff_setInt(led_value, LED_Buffer, 5);
        }
}

// LEDs of a display line at a tick of its slot: the display content (not with the
// display off), the test overlay and the indicators during LED_ON_TICKS, the charge
// indicators (line 5) during LED_CHARGE_TICKS
// Brightness set by the client ([0xF2, ticks], 1-6, 6 = 100 % of the line slot; 0 or
// a new connection: LED_ON_TICKS)
static uint8_t display_on_ticks = LED_ON_TICKS;
// Blink ([0xF2, ticks, on, off]): the whole display on during `on` ticks of 0.25 ms,
// off during `off` ticks (e.g. 16/16 = 125 Hz), until the disconnection; 0/0: steady
static uint8_t blink_on_ticks, blink_off_ticks, blink_tick;
static bool blink_dark;

static uint8_t line_bits(int line, uint8_t tick)
{
    uint8_t bits = 0;
    if (tick < display_on_ticks && display_mode != DISPLAY_OFF && !blink_dark) {
        bits = LED_Buffer[line] | LED_overlay[line] | (line == 5 ? LED_indicators : 0);
    }
    if (line == 5 && tick < LED_CHARGE_TICKS) {
        bits |= LED_charge_indicators;
    }
    return bits;
}

// Every 0.25 ms (timer0): brightness within the line slot (see LED_TICKS_PER_LINE)
static void timer_cb(void)
{
    static uint8_t line_tick = 0, shown = 0;
    if (led_sense_timer_isr()) {
        return; // timer0 drives the LED sensing instead
    }
    if (blink_on_ticks) {
        if (++blink_tick >= (blink_dark ? blink_off_ticks : blink_on_ticks)) {
            blink_tick = 0;
            blink_dark = !blink_dark;
        }
    } else {
        blink_dark = false;
    }
    if (!LED_Display_state) {
        return;
    }
    if (++line_tick < LED_TICKS_PER_LINE) {
        uint8_t bits = line_bits(current_line, line_tick);
        if (bits != shown) {
            if (bits) {
                LED_segments(bits);
            } else {
                LED_line_off(current_line);
            }
            shown = bits;
        }
        return;
    }
    line_tick = 0;
    {
        // on each timer callback, swap LED lines so that each line is written to
        // after each line has been written to, refresh the menu
            current_line++;
            current_line%=6;
            if(current_line == 0)
            {
                    counter_ms++;
                    if(counter_ms >=55)// every 495ms
                    {
                        counter_ms = 0;
                        counter_time++;
                        // no arch_printf() here: it allocates from the kernel heap,
                        // which is not safe from an interrupt
                    }
                    // The fluid simulation is too heavy for this 1.5 ms interrupt (it
                    // starved BLE and the watchdog): fluid_timer_cb() updates LED_Buffer
                    if (user_state != FLUID_MODE) {
                        memset(LED_Buffer,0x00,sizeof(LED_Buffer));
                        refreshMenu();
                    }
            }

            shown = line_bits(current_line, 0);
            LED_line_on(current_line, shown);
    }
}

void start_main_timer(void);

int8_t user_con_rssi = 127;

// Asks the stack for the RSSI of the connection (answer: GAPC_CON_RSSI_IND in
// user_catch_rest_hndl). An error completion is ignored in app_task.c (GAPC_GET_CON_RSSI).
static void request_con_rssi(void) {
    if (!app_env[0].connection_active) {
        return;
    }
    struct gapc_get_info_cmd *cmd = KE_MSG_ALLOC(GAPC_GET_INFO_CMD,
                                                 KE_BUILD_ID(TASK_GAPC, app_env[0].conidx),
                                                 TASK_APP, gapc_get_info_cmd);
    cmd->operation = GAPC_GET_CON_RSSI;
    KE_MSG_SEND(cmd);
}

static void read_and_notify_accel(void) {
    // link RSSI every 3rd sample (~4 Hz), sent with the following samples
    static uint8_t rssi_div;
    if (++rssi_div >= 3) {
        rssi_div = 0;
        request_con_rssi();
    }

    accel_data_t data;
    if (!accel_cmd_readaccel(&data)) {
        // the I2C setup was lost (e.g. peripherals powered down by sleep):
        // re-initialize, the next tick will read again
        accel_init();
        accel_config();
        return;
    }
    // cache converted-to-mg values for display (avoid I2C from ISR)
    accel_data_t mg = data;
    accel_convert_to_mg(&mg, sens);
    g_last_accel_mg = mg;

    #if (BLE_CUSTOM1_SERVER)
        update_accel_data(&sens, &data); // Send real accelerometer data (raw)
        notify_accel_data(&sens, &data); // notify corresponding devices
    #endif
}

void user_accel_streaming(bool enable) {
    if (enable == accel_streaming) {
        return;
    }
    accel_streaming = enable;
    arch_printf("Accel streaming: %d\r\n", enable);
    // green "steps" indicator while the accelerometer is streamed
    if (enable) {
        LED_indicators |= LED_IND_STEPS;
    } else {
        LED_indicators &= ~LED_IND_STEPS;
    }

    if (enable) {
        // Keep the I2C peripheral powered while streaming (sleep turns it off)
        arch_force_active_mode();
        accel_init();
        accel_config();
        sens = SENS_16G;

        if (!has_timer_started) {
            has_timer_started = true;
            start_main_timer();
        }
    } else if (!LED_Display_state) {
        arch_restore_sleep_mode();
    }
}

// ---- PPG (heart-rate sensor) streaming ----
static bool ppg_streaming = false;
// main timer ticks (100 ms) without notification, so that the client can read the
// result of a register read from the characteristic value
static uint8_t ppg_hold = 0;
// the sensor may be running although ppg_streaming is false: configured by the client
// (LED, mode, registers: its LED can light up without notifications) or a ppg_start()
// that failed halfway. Stopping it on a disconnection must not depend on ppg_streaming
// (seen: green LED still blinking after the app disconnected)
static bool ppg_touched = false;

void user_ppg_streaming(bool enable) {
    if (enable ? (ppg_streaming || suota_active || led_sense_active())
               : !(ppg_streaming || ppg_touched)) {
        return;
    }
    if (enable) {
        arch_force_active_mode(); // keep the I2C peripheral powered (as for the accel)
        accel_init();             // I2C controller set up
        ppg_touched = true;       // before: a failure halfway may leave it running
        ppg_streaming = ppg_start();
        arch_printf("PPG start: %d\r\n", ppg_streaming);
        if (ppg_streaming) {
            LED_indicators |= LED_IND_HEART; // red heart indicator while the PPG runs
        } else {
            arch_restore_sleep_mode();
            return;
        }
        if (!has_timer_started) {
            has_timer_started = true;
            start_main_timer();
        }
    } else {
        ppg_streaming = false;
        ppg_touched = false;
        LED_indicators &= ~LED_IND_HEART;
        accel_init();             // I2C controller set up (configured only, or lost)
        ppg_stop();
        arch_restore_sleep_mode();
        arch_printf("PPG stop\r\n");
    }
}

// ---- Room light check (10 s button reset) ----
// The 10 s button reset only resets a ring that isn't worn: its PPG sensor, LEDs off,
// must see room light (ppg_light_begin(), PPG_LIGHT_ROOM). Worn, the finger keeps it
// dark: no reset, and the light is checked again every second while the button stays
// held (in a dark room, a phone's light does it). Reset at once while charging (P0_7
// low: a cradle can keep the sensor dark), during a firmware update, or if the sensor
// doesn't answer (it mustn't block the reset).
static bool light_check_running;
static bool light_restart_ppg; // PPG streaming stopped by the check: restart it after

static void light_check_end(void)
{
    light_check_running = false;
    arch_restore_sleep_mode();
    if (light_restart_ppg) {
        light_restart_ppg = false;
        user_ppg_streaming(true);
    }
}

// The button was released (or a firmware update starts) during a check: no reset
static void light_check_stop(void)
{
    if (light_check_running) {
        if (button_hold_timer_hnd != EASY_TIMER_INVALID_TIMER) {
            app_easy_timer_cancel(button_hold_timer_hnd); // light_check_cb()
            button_hold_timer_hnd = EASY_TIMER_INVALID_TIMER;
        }
        ppg_stop();
        light_check_end();
    }
}

static void light_check_cb(void)
{
    button_hold_timer_hnd = EASY_TIMER_INVALID_TIMER;
    int32_t light = ppg_light_read();
    light_check_end();
    arch_printf("Room light: %d\r\n", (int)light);
    if (light < 0 || light > PPG_LIGHT_ROOM) {
        platform_reset(RESET_NO_ERROR);
    }
    button_hold_timer_hnd = app_easy_timer(LIGHT_RECHECK_TIME, button_reset_timer_cb);
}

static void light_check_start(void)
{
    bool charging = !GPIO_GetPinStatus(GPIO_PORT_0, GPIO_PIN_7);
    if (charging || suota_active) {
        platform_reset(RESET_NO_ERROR);
    }
    light_restart_ppg = ppg_streaming;
    user_ppg_streaming(false); // the check uses the sensor: stops a client's setup too
    arch_force_active_mode();  // keep the I2C peripheral powered
    accel_init();              // I2C controller set up
    light_check_running = true;
    if (!ppg_light_begin()) {
        ppg_stop();
        light_check_end();
        platform_reset(RESET_NO_ERROR);
    }
    // the button timer: a release cancels it (app_button_press_cb())
    button_hold_timer_hnd = app_easy_timer(PPG_LIGHT_SETTLE_MS / 10, light_check_cb);
}
// ---- end room light check ----

static uint16_t fluid_steps, fluid_calls;
static uint32_t fluid_busy; // 625 us slots spent in refreshMenu() (fluid)

// Battery reading (P0_1, ADC, battery through a divider; ~323 at rest when full,
// ~329 on the charger), mean of 4 samples
static uint16_t battery_adc(void)
{
    adc_config_t cfg = { .mode = ADC_INPUT_MODE_SINGLE_ENDED, .sign = false, .attn = true };
    adc_init(&cfg);
    arch_asm_delay_us(20);
    adc_set_se_input(ADC_INPUT_SE_P0_1);
    uint32_t sum = 0;
    for (int i = 0; i < 4; i++) {
        sum += adc_get_sample();
    }
    adc_disable();
    return (uint16_t)((sum + 2) / 4);
}

// [0xF5]: fluid step rate since the last read, charging pin, battery ADC readings
static void debug_read(void)
{
    static uint32_t last_time;
    uint32_t now = lld_evt_time_get(); // 625 us units
    uint16_t ms = (uint16_t)((((now - last_time) & 0x07FFFFFF) * 625) / 1000);
    last_time = now;

    uint16_t p01 = battery_adc();
    adc_config_t cfg = { .mode = ADC_INPUT_MODE_SINGLE_ENDED, .sign = false, .attn = true };
    adc_init(&cfg);
    uint16_t vbat = (uint16_t)adc_get_vbat_sample(false);
    adc_disable();

    uint16_t busy_ms = (uint16_t)(fluid_busy * 625 / 1000);
    uint8_t r[14] = {0xF5, fluid_steps, fluid_steps >> 8, fluid_calls, fluid_calls >> 8,
                     ms, ms >> 8, GPIO_GetPinStatus(GPIO_PORT_0, GPIO_PIN_7),
                     p01, p01 >> 8, vbat, vbat >> 8, busy_ms, busy_ms >> 8};
    fluid_steps = fluid_calls = 0;
    fluid_busy = 0;
    set_ppg_value(r, sizeof(r));
    ppg_hold = 10;
}

// Register access from the client, to experiment (writes to the PPG characteristic):
//   [reg, value]        write a register
//   [0xFE, reg, n]      read n registers (n <= 16): the characteristic value becomes
//                       [0xFE, reg, n, values...] and notifications pause for 1 s
//   [0xFC, enable]      automatic gain control on (1) / off (0)
//   [0xFB, led]         LED of the LED channel: 0x10 green, 0x20 IR, 0x40 red, 0 off
//   [0xFA, mode]        0 heart rate, 1 SpO2 (PPG_MODE_*; back to 0 at each start)
//   [0xF9, red (2 bytes), IR (2 bytes)]  SpO2 optical leak, little endian
//                       (ppg_set_leak(): the client keeps it, e.g. per ring name)
//   [0xF8]              measure the SpO2 optical leak (ring off the finger, in the dark)
//   [0xF7, red, IR]     SpO2 LED currents (0: default)
//   [0xF5]              debug read, characteristic value [0xF5, fluid steps (2 bytes),
//                       fluid timer calls (2), time (2, ms), charging pin P0_7,
//                       ADC P0_1 (2), VBAT3V (2), fluid busy time (2, ms)] (little
//                       endian), counters reset
//   [0xF6, line, mask]  display test: also light the LEDs of mask (bit i = segment i)
//                       on line 0-5 (5: P2_9, not used by the display); line 0xFF:
//                       clear all
//   [0xF4, mode]        display mode: 0 fluid, 1 ring ID, 2 off (as the long press)
//   [0xF2, ticks]       display brightness: LEDs on during 1-6 of the 6 ticks of a line
//                       (6: 100 %; 0: default LED_ON_TICKS), until the disconnection
//   [0xF2, ticks, on, off]  the same + blink: display on for `on` ticks, off for `off`
//                       (0.25 ms ticks; 16, 16 = 125 Hz; 0, 0 = steady)
//   [0xF1]              temperature: characteristic value [0xF1, status, RC16M count
//                       (2 bytes, little endian)], status 1: none in the last 3 s
//                       (clock_temperature_update())
// These command bytes are also trim registers (0xF0-0xFB) of the sensor: they can't
// be written with [reg, value]. Needs the I2C controller (set up 5 s after boot or
// by a subscription).
// Temperature from a clock: the RC16M oscillator counted against the crystal
// (get_rc16m_count(): XTAL16M cycles in 1024 RC16M cycles), the radio's own temperature
// proxy for its recalibrations. Fewer counts when warmer: ~9.5 counts per C on LibRing_6B
// between 7.5 and 42 C (11.2 below 22 C, 8.4 above; the SDK assumes 24 counts ~ 5 C).
// Relative: the clients convert it with references per ring (shared/apps/ppg). The temperature
// of the ring itself. Measured every second by the main timer, only when the clock
// measurement block (CLK_REF_*) is free: it is shared with the RCX calibration that the
// BLE sleep timing depends on (measuring during it would corrupt that calibration).
extern uint8_t rcx_cal_in_progress;     // arch_system.c
static uint16_t rc16m_count;            // last RC16M count
static uint32_t rc16m_time;             // when (lld_evt_time_get(), 625 us units)

static void clock_temperature_update(void)
{
    static uint8_t ticks;
    if (ticks < 10) {
        ticks++;
        return;
    }
    if (rcx_cal_in_progress || (GetWord16(CLK_REF_SEL_REG) & 0x0004)) {
        return; // next tick
    }
    ticks = 0;
    rc16m_count = get_rc16m_count();
    rc16m_time = lld_evt_time_get();
}

static void clock_temperature_read(void)
{
    uint32_t age = (lld_evt_time_get() - rc16m_time) & 0x07FFFFFF;
    uint8_t r[4] = {0xF1, (rc16m_count && age < 4800) ? 0 : 1, rc16m_count & 0xFF, rc16m_count >> 8};
    set_ppg_value(r, sizeof(r));
}

void user_ppg_config(const uint8_t *value, uint16_t len) {
    if (suota_active || !has_timer_started) {
        return;
    }
    if (len >= 2 && value[0] == LED_SENSE_CMD) { // ledsense/led_sense.h
        led_sense_cmd(value, len);
        return;
    }
    // everything but the display mode, the LED overlay and the clock temperature may
    // start the sensor: stopped on disconnection (user_ppg_streaming(false))
    if (!((len == 2 && (value[0] == 0xF4 || value[0] == 0xF2)) || (len == 4 && value[0] == 0xF2) || (len == 3 && value[0] == 0xF6) || (len == 1 && value[0] == 0xF1))) {
        ppg_touched = true;
    }
    if (len == 2 && value[0] == 0xFC) {
        ppg_agc_enable(value[1]);
    } else if (len == 2 && value[0] == 0xFB) {
        ppg_set_led(value[1]);
    } else if (len == 2 && value[0] == 0xFA) {
        ppg_set_mode(value[1]);
    } else if (len == 5 && value[0] == 0xF9) {
        ppg_set_leak(value[1] | (value[2] << 8), value[3] | (value[4] << 8));
    } else if (len == 1 && value[0] == 0xF8) {
        ppg_measure_leak();
    } else if (len == 3 && value[0] == 0xF7) {
        ppg_set_spo2_currents(value[1], value[2]);
    } else if (len == 1 && value[0] == 0xF5) {
        debug_read();
    } else if ((len == 2 || len == 4) && value[0] == 0xF2) {
        display_on_ticks = (value[1] && value[1] <= LED_TICKS_PER_LINE) ? value[1] : LED_ON_TICKS;
        bool blink = len == 4 && value[2] && value[3];
        blink_on_ticks = blink ? value[2] : 0;
        blink_off_ticks = blink ? value[3] : 0;
    } else if (len == 2 && value[0] == 0xF4) {
        if (value[1] <= DISPLAY_OFF) {
            display_set_mode((display_mode_t)value[1]);
        }
    } else if (len == 3 && value[0] == 0xF6) {
        if (value[1] < 6) {
            LED_overlay[value[1]] = value[2] & 0x7F;
        } else {
            memset(LED_overlay, 0, sizeof(LED_overlay));
        }
    } else if (len == 1 && value[0] == 0xF1) {
        clock_temperature_read();
    } else if (len == 2) {
        hx3918_write_reg(value[0], value[1]);
    } else if (len == 3 && value[0] == 0xFE && value[2] <= 16) {
        uint8_t result[3 + 16];
        memcpy(result, value, 3);
        if (hx3918_read_regs(value[1], &result[3], value[2])) {
            set_ppg_value(result, 3 + value[2]);
            ppg_hold = 10;
        }
    }
}

// Motion level for the PPG packets: largest change of the acceleration between two
// main timer ticks (100 ms) over the last second, in 8 mg units
static uint8_t ppg_motion(void) {
    static accel_data_t prev;
    static uint8_t history[10], idx;
    accel_data_t a = g_last_accel_mg;
    int32_t d = (a.x > prev.x ? a.x - prev.x : prev.x - a.x)
              + (a.y > prev.y ? a.y - prev.y : prev.y - a.y)
              + (a.z > prev.z ? a.z - prev.z : prev.z - a.z);
    prev = a;
    history[idx] = d / 8 > 255 ? 255 : (uint8_t)(d / 8);
    idx = (idx + 1) % 10;
    uint8_t level = 0;
    for (int i = 0; i < 10; i++) {
        if (history[i] > level) {
            level = history[i];
        }
    }
    return level;
}

static void ppg_poll(void) {
    ppg_set_motion(ppg_motion());
    if (ppg_hold) {
        ppg_hold--;
        return;
    }
    uint8_t packet[PPG_PACKET_MAX];
    uint8_t len = ppg_read(packet);
    if (len) {
        notify_ppg_data(packet, len);
    }
}
// ---- end PPG streaming ----

// Battery, every 10 s (main timer): raw reading (battery_adc(), P0_1) and charging pin
// (P0_7 low), and a percentage estimated by the ring, which learns its own range:
// - charge_offset: how much the charging current raises the reading, measured 30 s after
//   each plug-in / removal (or end of charge) against the last reading before it;
// - full_reading: the resting reading 30 s after a charge that reached the plateau
//   (update_charging()), instead of the default 323.
// Learned values are kept in RAM (a reset or a flash starts again from the defaults).
// The percentage maps the reading (minus the offset while charging) to volts, full_reading
// = 4.15 V, then a LiPo curve. While charging: at most 99 % until the plateau.
// Battery characteristic (8 bytes): reading (big-endian), charging, 0x02 (this format),
// percentage, full_reading - 200, charge_offset, learned (bit 0: offset, bit 1: full).
// Scan response (manufacturer data): user_scan_rsp_data[8] bit 2 = charging, bits 3-4 =
// learned (as above), [9] = reading - 200, [10] = %.
static bool charge_full;                // charge plateau reached (update_charging())
static uint16_t full_reading = 323;
static uint8_t charge_offset = 20;      // ring C7: 311 off the charger, 331 on it
static uint8_t battery_learned;

static uint8_t battery_percent(uint16_t reading, bool charging)
{
    static const uint16_t curve_mv[] = {4150, 4050, 3950, 3870, 3800, 3750, 3700, 3650, 3600, 3500, 3400};
    static const uint8_t curve_pct[] = { 100,   90,   78,   65,   50,   40,   30,   20,   12,    5,    0};
    int32_t r = (int32_t)reading - (charging ? charge_offset : 0);
    int32_t mv = r * 4150 / full_reading;
    uint8_t pct = 0;
    if (mv >= curve_mv[0]) {
        pct = 100;
    } else {
        for (uint8_t i = 0; i + 1 < sizeof(curve_mv) / sizeof(curve_mv[0]); i++) {
            if (mv >= curve_mv[i + 1]) {
                pct = curve_pct[i + 1] + (uint8_t)((curve_pct[i] - curve_pct[i + 1]) *
                      (mv - curve_mv[i + 1]) / (curve_mv[i] - curve_mv[i + 1]));
                break;
            }
        }
    }
    if (charging) {
        pct = charge_full ? 100 : (pct > 99 ? 99 : pct);
    }
    return pct;
}

static void update_battery(void)
{
    static uint8_t ticks;
    static bool was_charging, full_at_change;
    static uint16_t reading_before;   // last reading before the last change
    static uint16_t last_reading;
    static uint8_t since_change = 255; // 10 s steps since the charging pin changed
    if (ticks++ != 0) {
        if (ticks >= 100) {
            ticks = 0;
        }
        return;
    }
    uint16_t adc = battery_adc();
    bool charging = !GPIO_GetPinStatus(GPIO_PORT_0, GPIO_PIN_7);

    // learning
    if (last_reading != 0 && charging != was_charging) {
        reading_before = last_reading;
        full_at_change = charge_full;   // the plateau, before the end of the charge
        since_change = 0;
    } else if (since_change < 255) {
        since_change++;
    }
    if (since_change == 3) { // 30 s after the change: settled
        int16_t delta = charging ? (int16_t)(adc - reading_before) : (int16_t)(reading_before - adc);
        if (delta >= 3 && delta <= 60) {
            charge_offset = (battery_learned & 0x01) ? (uint8_t)((charge_offset * 3 + delta + 2) / 4)
                                                     : (uint8_t)delta;
            battery_learned |= 0x01;
        }
        if (!charging && full_at_change && adc > 250 && adc < 400) {
            full_reading = (battery_learned & 0x02) ? (uint16_t)((full_reading * 3 + adc + 2) / 4) : adc;
            battery_learned |= 0x02;
        }
    }
    if (!charging) {
        charge_full = false;
    }
    was_charging = charging;
    last_reading = adc;

    uint8_t pct = battery_percent(adc, charging);
#if (BLE_CUSTOM1_SERVER)
    uint8_t value[8] = { // DEF_SVC1_BATT_CHAR_LEN
        adc >> 8, adc & 0xFF, charging, 0x02, pct,
        (uint8_t)(full_reading > 200 ? full_reading - 200 : 0), charge_offset, battery_learned,
    };
    set_batt_value(value, sizeof(value));
#endif
    uint8_t level = adc <= 200 ? 1 : adc >= 455 ? 255 : (uint8_t)(adc - 200);
    // flags: bit 2 charging, bits 3-4 charging offset / full reading learned
    uint8_t *mfr = user_scan_rsp_data;
    uint8_t flags = (mfr[8] & ~0x1C) | (charging ? 0x04 : 0x00) | (uint8_t)(battery_learned << 3);
    if (level == mfr[9] && flags == mfr[8] && pct == mfr[10]) {
        return;
    }
    mfr[8] = flags;
    mfr[9] = level;
    mfr[10] = pct;
    // Advertising in progress: update it (else the next start uses user_scan_rsp_data).
    // Same content as at the start: our data, then the name (the ROM adds the flags),
    // and the scan response.
    if (ke_state_get(TASK_APP) == APP_CONNECTABLE) {
        uint8_t buf[sizeof(user_adv_data) + 2 + USER_DEVICE_NAME_LEN];
        memcpy(buf, user_adv_data, sizeof(user_adv_data));
        buf[sizeof(user_adv_data)] = USER_DEVICE_NAME_LEN + 1;
        buf[sizeof(user_adv_data) + 1] = GAP_AD_TYPE_COMPLETE_NAME;
        memcpy(&buf[sizeof(user_adv_data) + 2], USER_DEVICE_NAME, USER_DEVICE_NAME_LEN);
        app_easy_gap_update_adv_data(buf, sizeof(buf), user_scan_rsp_data, sizeof(user_scan_rsp_data));
    }
}

// Charge indicators, every 100 ms (main timer), while the charger charges (P0_7 low):
// red heart, then green steps once the battery reading stops rising (the charger's
// constant-voltage phase, ~80-90 %: "full", as generous as the stock firmware's 100 %).
// The reading can't be compared with a fixed level: the charging current raises it
// (ring C7: 311 off the charger, 331 on it). Green stays until the ring leaves the
// charger. Off the charger (or once the charger has finished, P0_7 high): off.
// With the display off, the LED scan runs for these indicators alone.
#define CHARGE_PLATEAU_S 300 // no new high of the reading for 5 min: green
static void update_charging(void)
{
    static uint16_t sum, peak_x10, flat_s;
    static uint8_t ticks;
    static bool full;
    if (GPIO_GetPinStatus(GPIO_PORT_0, GPIO_PIN_7)) { // not charging
        sum = peak_x10 = flat_s = ticks = 0;
        full = false;
        LED_charge_indicators = 0;
    } else {
        sum += battery_adc();
        if (++ticks == 10) { // every second: mean reading x10
            uint16_t mean_x10 = sum;
            sum = ticks = 0;
            if (mean_x10 >= peak_x10 + 10) { // new high by >= 1 count: still rising
                peak_x10 = mean_x10;
                flat_s = 0;
            } else if (++flat_s >= CHARGE_PLATEAU_S) {
                full = true;
                charge_full = true; // update_battery(): 100 %, and learns the full reading
            }
        }
        LED_charge_indicators = full ? LED_IND_STEPS : LED_IND_HEART;
    }

    bool lit = LED_charge_indicators != 0;
    if (display_started && display_mode == DISPLAY_OFF && !led_sense_active()) {
        if (lit && !LED_Display_state) {
            LED_GPIO_mode(1);
        } else if (!lit && LED_Display_state) {
            LED_GPIO_mode(0);
            if (display_off_keeps_awake) {
                arch_force_active_mode(); // LED_GPIO_mode(0) restored the sleep mode
            }
        }
    }
}

static void main_timer_cb(void) {

    if (suota_active) {
        start_main_timer();
        return;
    }
    update_charging();
    update_battery();
    clock_temperature_update();

    if (accel_streaming) {
        read_and_notify_accel();
    }

    if (ppg_streaming) {
        ppg_poll();
    }

    if (!user_run) {
        start_main_timer();
        return; 
    }

    if (user_state == DEFAULT) {
        // default nothing state
        LED_GPIO_mode(0);
        user_run = false; 
    }
     else if (user_state == ACCEL_INIT) {
        
        // LED_GPIO_mode(0); 
        
        // // Reinitialize and reconfigure accelerometer in case it was powered down during sleep
        // accel_init();
        // accel_config();
        LED_GPIO_mode(1);
        arch_force_active_mode();

        bool accel_init_out = accel_init(); 

        bool accel_cfg_out = accel_config(); 

        // TODO: fix this; in the initial fluid calibration, we set sensitivity to 
        // 16G but reinit so we interpret as 16G but ring is measuring in like 4G or some default value
        bool accel_set_sens_out = 1; 
        // bool accel_set_sens_out = accel_cmd_set_sensitivity(SENS_16G);
        
        // accel_cmd_get_sensitivity(&sens); 
        sens = SENS_16G;

        // if (accel_init_out) {
        //     led_value = 1;
        // } else {
        //     led_value = 11; 
        // } 
        led_value = (accel_init_out << 2) | (accel_cfg_out << 1) | accel_set_sens_out;
        
        // stop after running once
        user_run = false; 
    }
    else if (user_state == FLUID_MODE) {
        if (display_wanted()) {
            LED_GPIO_mode(1); // e.g. back on after an aborted firmware update
        }

        // Expose a compact debug view of the fluid state over the accel notification:
        // x = bitmask of y=0..7 for grid x=0
        // y = bitmask of y=0..7 for grid x=1
        // z = bitmask of y=0..7 for grid x=2
        // accel_data_t data;
        // data.x = 0;
        // data.y = 0;
        // data.z = 0;

        // for (int yy = 0; yy < 8; yy++) {
        //     if (fluid_5x25_get(&g_fluid, 0, yy) != 0) data.x |= (1u << yy);
        //     if (fluid_5x25_get(&g_fluid, 1, yy) != 0) data.y |= (1u << yy);
        //     if (fluid_5x25_get(&g_fluid, 2, yy) != 0) data.z |= (1u << yy);
        // }

        // #if (BLE_CUSTOM1_SERVER)
        //     update_accel_data(&sens, &data);
        //     notify_accel_data(&sens, &data);
        // #endif

        if (!accel_streaming) {
            read_and_notify_accel(); // still needed for the fluid display
        }
        // the fluid itself is stepped by fluid_timer_cb() (100 Hz)

        user_run = true;
    } else if (user_state == BATT_MODE) {
        LED_GPIO_mode(1); 
        
        adc_config_t cfg =
        {
            .mode = ADC_INPUT_MODE_SINGLE_ENDED,
            .sign = true,
            .attn = true
        };

        adc_init(&cfg);
        arch_asm_delay_us(20);
        adc_set_se_input(ADC_INPUT_SE_P0_1); // Read the dedicated ADC pin!
        uint32_t sample1 = adc_get_sample();
        arch_asm_delay_us(2);
        
        cfg.sign = false;
        adc_init(&cfg);
        adc_set_se_input(ADC_INPUT_SE_P0_1);
        uint32_t sample2 = adc_get_sample();
        
        uint32_t raw_adc = (sample1 + sample2);
        adc_disable();

        // led_value = (uint8_t)(raw_adc & 0xFF); 
        

        #if (BLE_CUSTOM1_SERVER)
            update_batt_data(raw_adc); // Send real accelerometer data (raw)
            notify_batt_data(raw_adc); // notify corresponding devices
        #endif
        user_run = true; 
    } else if (user_state == BT_INIT) {
        
        // // Skip accelerometer reads - just send test data
        // accel_data_t data; 
        // accel_cmd_readaccel(&data); 
        // accel_convert_to_mg(&data, sens); 

        // #if (BLE_CUSTOM1_SERVER)
        //     uint8_t out = update_accel_data(&data);
        //     led_value = out; 
        // #endif

        LED_GPIO_mode(0); 
        arch_force_active_mode();
        
        // Reinitialize and reconfigure accelerometer in case it was powered down during sleep
        accel_init();
        accel_config();

        
        user_run = false; 
        // user_run = true;
    } else if (user_state == BT_NOTIF) {
        // Force active mode to prevent sleep from powering down I2C peripheral
        
        if (!accel_streaming) {
            read_and_notify_accel();
        }
        
        user_run = true; // Continuous updates
    } else {
        // Restore sleep mode after operations complete
        arch_restore_sleep_mode();
        // stop running if invalid state
        user_run = false; 
    }

    start_main_timer();
}


void start_refresh_timer(void)
{
        static tim0_2_clk_div_config_t clk_div_config =
        {
            .clk_div  = TIM0_2_CLK_DIV_8
        };
        timer0_2_clk_enable();
        timer0_2_clk_div_set(&clk_div_config);
        timer0_set_pwm_high_counter(0);
        timer0_set_pwm_low_counter(0);
        // Set timer with 2MHz source clock divided by 10 so Fclk = 2MHz/10 = 200kHz
        timer0_init(TIM0_CLK_FAST, PWM_MODE_ONE, TIM0_CLK_DIV_BY_10);
        // Period: 50 / 200 kHz = 0.25 ms (6 ticks per display line, see LED_TICKS_PER_LINE)
        timer0_set_pwm_on_counter(50);
        timer0_register_callback(timer_cb);
}

void start_main_timer(void) {
    // Timer interval in 10ms units (50 = 500ms, 10 = 100ms, 5 = 50ms)
    // Safe range: 5-10 (50-100ms) for 10-20Hz update rate
    main_timer_hnd = app_easy_timer(10, main_timer_cb); // 50ms = 20Hz
}

static void app_wakeup_cb(void)
{
    // If state is not idle, ignore the message
    if (ke_state_get(TASK_APP) == APP_CONNECTABLE)
    {
        default_advertise_operation();
    }
}

static void app_resume_system_from_sleep(void)
{
    if (GetBits16(SYS_STAT_REG, PER_IS_DOWN))
    {
        periph_init();
    }

    if (arch_ble_ext_wakeup_get())
    {
        arch_set_sleep_mode(app_default_sleep_mode);
        arch_ble_force_wakeup();
        arch_ble_ext_wakeup_off();
        app_easy_wakeup();
    }
}

// BLE device name, "LibRing_SR08_" + the ring ID (see ring_id())
char user_device_name[] = USER_DEVICE_NAME_PREFIX "000";

// BLE address read from the OTP by the SDK (arch_system.c), blank on these rings.
// When not null, the BLE stack uses it instead of the address in the image (nvds.c).
extern struct bd_addr dev_bdaddr;

// The default BLE address (CFG_NVDS_TAG_BD_ADDRESS), byte-reversed: suota_flash.py
// replaces the copies of it in the normal byte order with each ring's own address.
static const uint8_t default_bd_addr_reversed[NVDS_LEN_BD_ADDRESS] =
    {0x48, 0x23, 0x35, 0xF4, 0x00, 0x10}; // keep in sync with CFG_NVDS_TAG_BD_ADDRESS

// The BLE address the stack uses (in little endian): from the OTP, else from the image
static bool get_bd_address(uint8_t addr[NVDS_LEN_BD_ADDRESS])
{
    nvds_tag_len_t len = NVDS_LEN_BD_ADDRESS;
    return nvds_get_func(NVDS_TAG_BD_ADDRESS, &len, addr) == NVDS_OK
        && len == NVDS_LEN_BD_ADDRESS;
}

static bool is_default_bd_address(const uint8_t addr[NVDS_LEN_BD_ADDRESS])
{
    for (int i = 0; i < NVDS_LEN_BD_ADDRESS; i++) {
        if (addr[i] != default_bd_addr_reversed[NVDS_LEN_BD_ADDRESS - 1 - i]) {
            return false;
        }
    }
    return true;
}

#define FLASH_UID_LEN 16

// Unique ID of the SPI flash chip (Read Unique ID, 0x4B), programmed in the factory:
// the DA14585 itself has no unique ID. 16 bytes are read, not the 8 of
// spi_flash_read_unique_id(): the Puya flash of these rings has a 128-bit ID whose
// first 8 bytes are a lot code ("BP220533" + 0x15), the same for all the rings of a
// lot. Chips without a unique ID return a constant byte (00/FF).
static bool read_flash_unique_id(uint8_t uid[FLASH_UID_LEN])
{
    bool ok = false;
    spi_flash_release_from_power_down();
    arch_asm_delay_us(50); // wake-up time (tRES1)
    // same sequence as spi_flash_read_unique_id()
    if (spi_flash_is_busy() == SPI_FLASH_ERR_OK) {
        spi_set_bitmode(SPI_MODE_8BIT);
        spi_cs_low();
        spi_access(SPI_FLASH_OP_RUID);
        for (int i = 0; i < 4; i++) {
            spi_access(0x00); // dummy bytes
        }
        for (int i = 0; i < FLASH_UID_LEN; i++) {
            uid[i] = spi_access(0x00);
        }
        spi_cs_high();
        for (int i = 1; i < FLASH_UID_LEN; i++) {
            if (uid[i] != uid[0]) {
                ok = true;
            }
        }
    }
    spi_flash_power_down(); // as after a SUOTA update, which wakes it up again
    return ok;
}

// 24 bits from all the unique ID bytes (FNV-1a hash, folded)
static uint32_t flash_unique_id_hash(const uint8_t uid[FLASH_UID_LEN])
{
    uint32_t h = 0x811C9DC5;
    for (int i = 0; i < FLASH_UID_LEN; i++) {
        h = (h ^ uid[i]) * 0x01000193;
    }
    return (h ^ (h >> 24)) & 0xFFFFFF;
}

// Rings flashed with the same image share its default BLE address, which confuses
// the hosts (they merge them into one device). Unless the ring has its own address
// (from the OTP, or written in the image by suota_flash.py), replace the last 3 bytes
// of the default one (48:23:35:F4:00:10) with a hash of the flash unique ID: a
// stable address per ring, 48:23:35:XX:YY:ZZ. Without a flash unique ID, the default
// address is kept (only the name differs, see ring_id()).
// Called by periph_init(), at boot before the BLE stack reads the address, but also
// at each wake-up: only the first call does something.
void user_bd_address_init(void)
{
    static bool done = false;
    if (done) {
        return;
    }
    done = true;

    uint8_t addr[NVDS_LEN_BD_ADDRESS];
    uint8_t uid[FLASH_UID_LEN];
    if (!get_bd_address(addr) || !is_default_bd_address(addr) || !read_flash_unique_id(uid)) {
        return;
    }
    uint32_t id = flash_unique_id_hash(uid);
    if (id == 0xF40010) {
        id ^= 1; // not the default address
    }
    addr[0] = id & 0xFF; // little endian: addr[0] is the last byte displayed
    addr[1] = (id >> 8) & 0xFF;
    addr[2] = (id >> 16) & 0xFF;
    memcpy(dev_bdaddr.addr, addr, NVDS_LEN_BD_ADDRESS);
}

// 12-bit ID of this ring, used in its name: the low 12 bits of its BLE address (as
// displayed: AA:BB:CC:DD:EE:FF -> EFF), unless it still has the default address
// (no address of its own and no flash unique ID, see user_bd_address_init()): then a
// random value (seeded by the TRNG at boot), which changes at each reboot.
// 4096 values: 2 rings can still have the same name, their addresses still differ.
static uint16_t ring_id(void)
{
    uint8_t addr[NVDS_LEN_BD_ADDRESS];
    if (get_bd_address(addr) && !is_default_bd_address(addr)) {
        // little endian: addr[0] is the last byte displayed
        return (uint16_t)((addr[1] & 0x0F) << 8 | addr[0]);
    }
    return co_rand_hword() & 0x0FFF;
}

static void user_device_name_init(void)
{
    static const char hex[] = "0123456789ABCDEF";
    uint16_t id = ring_id();
    g_ring_id = id; // shown by a long press
    char *digits = &user_device_name[sizeof(USER_DEVICE_NAME_PREFIX) - 1];
    digits[0] = hex[(id >> 8) & 0xF];
    digits[1] = hex[(id >> 4) & 0xF];
    digits[2] = hex[id & 0xF];
    // app_init() already copied the name for the GAP Device Name characteristic
    memcpy(device_info.dev_name.name, user_device_name, USER_DEVICE_NAME_LEN);
    device_info.dev_name.length = USER_DEVICE_NAME_LEN;
    arch_printf("Device name: %s\r\n", user_device_name);
}

void user_app_on_init(void)
{

     default_app_on_init();
     user_device_name_init(); // before advertising, which puts the name in the adv. data
     //  start_main_timer();
     arch_printf("Booted now\r\n");
     LED_GPIO_mode(0);

     // Initialize fluid simulation once at boot
     fluid_5x25_init(&g_fluid);
}

// Fluid simulation step, every 10 ms (the shortest easy timer). The fluid speed
// is set by the step rate: it originally ran after each LED frame (6 lines x
// 1.5 ms = 9 ms, ~111 Hz) and at 10 Hz (main timer) it was ~11x too slow.
// Running it here (main loop, not an interrupt) keeps it from starving BLE.
static void fluid_timer_cb(void)
{
    fluid_calls++;
    led_sense_poll();
    if (!suota_active && user_state == FLUID_MODE && LED_Display_state
            && display_mode == DISPLAY_FLUID) {
        uint32_t t0 = lld_evt_time_get();
        refreshMenu(); // fluid step + LED_Buffer update
        fluid_busy += (lld_evt_time_get() - t0) & 0x07FFFFFF;
        fluid_steps += FLUID_STEPS_PER_TICK;
    }
    fluid_timer_hnd = app_easy_timer(1, fluid_timer_cb); // 10 ms
}

static void fluid_start_cb(void)
{
    // Before the display is on: in other states, the timer0 interrupt overwrites
    // LED_Buffer (it may hold the ring ID after a long press during the first 5 s)
    user_state = FLUID_MODE;

    // The display (fluid simulation unless changed by a long press) also keeps
    // the system awake, so the accelerometer I2C bus stays powered
    display_started = true;
    if (display_wanted()) {
        LED_GPIO_mode(1);
    }
    accel_init();
    accel_config();
    sens = SENS_16G;

    user_run = true;
    // the main timer may already run if a client subscribed to accel during
    // the first 5 s (user_accel_streaming): don't start a second chain
    if (!has_timer_started) {
        has_timer_started = true;
        start_main_timer();
    }
    if (fluid_timer_hnd == EASY_TIMER_INVALID_TIMER) {
        fluid_timer_hnd = app_easy_timer(1, fluid_timer_cb);
    }
}

void user_app_on_db_init_complete(void)
{
    default_app_on_db_init_complete();

    // Start the display a few seconds after boot: if a firmware bug ever makes
    // the ring reset in a loop, this leaves a window to start a SUOTA update
    // (which pauses the display) and flash a fixed firmware
    app_easy_timer(500, fluid_start_cb); // 5 s
}

static void app_button_press_cb(void)
{
    app_resume_system_from_sleep();

    app_button_enable();

    bool pin_val = GPIO_GetPinStatus(GPIO_BUTTON_PORT, GPIO_BUTTON_PIN);
    #if (BLE_CUSTOM1_SERVER)
        // if (btn_send_enabled) {
        update_btn_data(pin_val); 
        notify_btn_data(pin_val);
        // }
    #endif 

    // if (!pin_val)
    // {
    //         if (button_hold_timer_hnd != EASY_TIMER_INVALID_TIMER)
    //         {
    //             app_easy_timer_cancel(button_hold_timer_hnd);
    //             button_hold_timer_hnd = EASY_TIMER_INVALID_TIMER;
    //         }
    //         return; // only set pressed when button goes from pressed to not pressed
    // }
    // arch_printf("Button was just pressed\r\n");

    // if (button_hold_timer_hnd != EASY_TIMER_INVALID_TIMER)
    // {
    //     app_easy_timer_cancel(button_hold_timer_hnd);
    // }
    // rising edge
    // Pressed: long press after 3 s (display mode), reset after 10 s if not worn.
    // Released: cancel whichever is pending (also a room light check). Taps do nothing.
    if (pin_val && button_hold_timer_hnd == EASY_TIMER_INVALID_TIMER) {
        button_hold_timer_hnd = app_easy_timer(LONG_PRESS_TIME, button_hold_timer_cb);
    } else if (!pin_val && button_hold_timer_hnd != EASY_TIMER_INVALID_TIMER) {
        app_easy_timer_cancel(button_hold_timer_hnd);
        button_hold_timer_hnd = EASY_TIMER_INVALID_TIMER;
        light_check_stop();
    }
}

void app_button_enable(void)
{
    app_easy_wakeup_set(app_wakeup_cb);
    wkupct_register_callback(app_button_press_cb);

    if (!GPIO_GetPinStatus(GPIO_BUTTON_PORT, GPIO_BUTTON_PIN))
    {
        wkupct_enable_irq(WKUPCT_PIN_SELECT(GPIO_BUTTON_PORT, GPIO_BUTTON_PIN), // select pin (GPIO_BUTTON_PORT, GPIO_BUTTON_PIN)
                          WKUPCT_PIN_POLARITY(GPIO_BUTTON_PORT, GPIO_BUTTON_PIN, WKUPCT_PIN_POLARITY_HIGH), // polarity low
                          1, // 1 event
                          0); // debouncing time = 0
    }else{
            wkupct_enable_irq(WKUPCT_PIN_SELECT(GPIO_BUTTON_PORT, GPIO_BUTTON_PIN), // select pin (GPIO_BUTTON_PORT, GPIO_BUTTON_PIN)
                              WKUPCT_PIN_POLARITY(GPIO_BUTTON_PORT, GPIO_BUTTON_PIN, WKUPCT_PIN_POLARITY_LOW), // polarity low
                              1, // 1 event
                              0); // debouncing time = 0
    }
}

#if (BLE_SUOTA_RECEIVER)
void on_suotar_status_change(const uint8_t suotar_event)
{
    if (suotar_event == SUOTAR_START) {
        light_restart_ppg = false;
        light_check_stop();        // before suota_active (ppg_stop() uses the I2C)
        user_ppg_streaming(false); // before suota_active (ppg_stop() uses the I2C)
        prox_enable(false);        // radio for the update only
        led_sense_end();           // LED pins and timer0 back to the display
        suota_active = true;
        LED_GPIO_mode(0);
        arch_force_active_mode(); // stay awake during the update (keeps the I2C setup)
    } else if (suotar_event == SUOTAR_END) {
        suota_active = false; // display resumes if the update was aborted
    }

#if (!SUOTAR_SPI_DISABLE)
    uint8_t dev_id;

    // Release the SPI flash memory from power down
    spi_flash_release_from_power_down();

    // Try to auto-detect the SPI flash memory
    spi_flash_auto_detect(&dev_id);

    // Disable the SPI flash memory protection (unprotect all sectors)
    spi_flash_configure_memory_protection(SPI_FLASH_MEM_PROT_NONE);

    if (suotar_event == SUOTAR_END)
    {
        // Power down the SPI flash memory
        spi_flash_power_down();
    }
#endif
}
#endif
void user_app_on_disconnect(struct gapc_disconnect_ind const *param)
{
    arch_printf("BLE Disconnected\r\n");
    // Advertising restarts when the proximity air operation (if any) has ended
    if (!prox_on_disconnect()) {
        default_app_on_disconnect(NULL);
    }
    user_con_rssi = 127;

    // everything the client started stops: streams, PPG sensor (even only configured),
    // LED overlays it set
    user_accel_streaming(false);
    light_restart_ppg = false; // a running room light check doesn't restart it after
    user_ppg_streaming(false);
    memset(LED_overlay, 0, sizeof(LED_overlay));
    display_on_ticks = LED_ON_TICKS;
    blink_on_ticks = blink_off_ticks = 0;
    led_sense_end();

    // if (main_timer_hnd != EASY_TIMER_INVALID_TIMER) {
    //     app_easy_timer_cancel(main_timer_hnd);
    //     main_timer_hnd = EASY_TIMER_INVALID_TIMER;
    // }

#if (BLE_BATT_SERVER)
    app_batt_poll_stop();
#endif

#if (BLE_SUOTA_RECEIVER)
    // Issue a platform reset when it is requested by the suotar procedure
    if (suota_state.reboot_requested)
    {
        // Reboot request will be served
        suota_state.reboot_requested = 0;

        // Platform reset
        platform_reset(RESET_AFTER_SUOTA_UPDATE);
    }
#endif

}

void user_app_on_connect(uint8_t conidx, struct gapc_connection_req_ind const *param)
{
    default_app_on_connection(conidx, param);
    arch_printf("BLE Connected\r\n");
}

// Advertising that couldn't start (refused by the stack): try again later, so that the
// ring never stays unreachable
static void adv_retry_cb(void)
{
    if (ke_state_get(TASK_APP) != APP_CONNECTED) {
        default_advertise_operation();
    }
}

void app_advertise_complete(const uint8_t status)
{
    if ((status != GAP_ERR_NO_ERROR) && (status != GAP_ERR_CANCELED))
    {
        arch_printf("Advertising failed: 0x%02x, retrying\r\n", status);
        app_easy_timer(20, adv_retry_cb); // 200 ms
        return;
    }

    if ((status == GAP_ERR_NO_ERROR) || (status == GAP_ERR_CANCELED))
    {

    }

    if (status == GAP_ERR_CANCELED)
    {
        arch_ble_ext_wakeup_on();
        app_button_enable();
    }
}

void user_catch_rest_hndl(ke_msg_id_t const msgid,
                          void const *param,
                          ke_task_id_t const dest_id,
                          ke_task_id_t const src_id)
{
    switch(msgid)
    {
        case GATTC_EVENT_REQ_IND:
        {
            // Confirm unhandled indication to avoid GATT timeout
            struct gattc_event_ind const *ind = (struct gattc_event_ind const *) param;
            struct gattc_event_cfm *cfm = KE_MSG_ALLOC(GATTC_EVENT_CFM, src_id, dest_id, gattc_event_cfm);
            cfm->handle = ind->handle;
            KE_MSG_SEND(cfm);
        } break;

        case GAPC_CON_RSSI_IND:
        {
            user_con_rssi = (int8_t)((struct gapc_con_rssi_ind const *)param)->rssi;
        } break;

        #if (BLE_CUSTOM1_SERVER)
        case CUSTS1_VAL_WRITE_IND:
        {
            struct custs1_val_write_ind const *ind = (struct custs1_val_write_ind const *)param;
            user_custs1_wr_ind_handler(msgid, ind, dest_id, src_id);
        } break;
        #endif

        default:
            break;
    }
}

/// @} APP
