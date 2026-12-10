#ifndef _LED_SENSE_H_
#define _LED_SENSE_H_

// The display LEDs as light sensors (experiment).
//
// The display is a matrix: 7 segment pins (anodes) x 6 line pins (cathodes, line 5 =
// indicators), all GPIOs, no driver. An LED is lit with its segment pin high and its
// line pin low. Reversed (segment low, line high), it doesn't light but its junction
// capacitance charges; light then discharges it (photocurrent): the time a floating pin
// takes to change state measures the light (shorter = brighter). As in Dietz et al.
// (MERL TR2003-35) and Hudson (UIST 2004).
//
// - lines: segment pins driven low, line pins high, then the line pins float: each
//   falls (to a 0 reading) with the photocurrent of the LEDs of its line.
// - segments: line pins driven high, segment pins low, then the segment pins float:
//   each rises (to a 1 reading) with the photocurrent of its LEDs (one per line).
// A pin that floats never has a forward-biased LED on it (all the other pins stay
// at the reverse-bias levels), so the lines and segments are measured separately.
//
// Times from SysTick (1 MHz reference clock): a 100 us tight loop right after the
// pins float, then timer0 (normally the display refresh) every 50 us.
//
// Commands: writes to the PPG characteristic (user_ppg_config()):
//   [0xF3, 0]                         stop: the display comes back
//   [0xF3, 1, what, period, max]      sense: what bit 0 = lines, bit 1 = segments
//                                     (both: one then the other); a measurement starts
//                                     every `period` x 10 ms at most (0: as fast as
//                                     possible), gives up after `max` x 100 ms (0: 1 s)
//   [0xF3, 2, line, segments]         emit: light the segments (bit i = segment pin i)
//                                     of one line (0-5), steadily (no scanning)
// Each sensing result is a notification of the PPG characteristic:
//   [0xF3, seq, kind, n, t0..t(n-1)]  kind 0 = lines (n = 6), 1 = segments (n = 7);
//                                     t = uint32 little endian, microseconds from the
//                                     float to the change, 0xFFFFFFFF = no change
//                                     before `max`
// The display is off meanwhile (as display mode 2). A disconnection stops everything.

#include <stdbool.h>
#include <stdint.h>

#define LED_SENSE_CMD 0xF3

// Command from the client (value[0] == LED_SENSE_CMD). Returns true if sensing or
// emitting is active afterwards (the caller turns the display off before, see
// user_proxr.c, and back on when it returns false)
bool led_sense_command(const uint8_t *value, uint16_t len);

// Sensing or emitting in progress (the LED pins belong to this module)
bool led_sense_active(void);

// Stop, LED pins and timer0 released (as off)
void led_sense_stop(void);

// From the timer0 interrupt: returns true if handled (sensing in progress)
bool led_sense_timer_isr(void);

// From the main loop every 10 ms: sends the results, starts the next measurement
void led_sense_poll(void);

#endif
