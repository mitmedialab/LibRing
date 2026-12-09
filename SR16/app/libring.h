/* libring.h -- the simple LibRing API for app code (main.c).
 * The patch (patch/sr16_patch255.c) calls app_setup() once and app_loop() from its main step.
 * Display: 25 x 7 dots (5 cells of 5 x 7), x = 0..24 left to right, y = 0..6 top to bottom.
 * While the app draws, the stock UI is muted; lr_display_release() (or a long press) gives it back.
 * STATUS: API + font ready, not linked into the patch yet (next step: hook the stock scan). */
#pragma once
#include <stdint.h>

#define LR_W 25
#define LR_H 7

/* app entry points (write them in main.c) */
void app_setup(void);
void app_loop(void);

/* display */
void lr_clear(void);
void lr_pixel(int x, int y, int on);
int  lr_char(int x, char c);                 /* draws one 5x7 glyph at column x; returns x + 5 */
int  lr_text(int x, const char *s);          /* draws a string from column x; returns the end column */
int  lr_text_width(const char *s);           /* 5 columns per character */
void lr_bitmap(const uint8_t *cols, int n);  /* n columns, bit 0 = top row (same format as the font) */
void lr_display_take(void);                  /* app owns the screen (stock UI muted) */
void lr_display_release(void);               /* stock UI again */

/* time + sensors (wrappers over the stock code / patch state) */
uint32_t lr_millis(void);
int      lr_button(void);                    /* 1 while the touch button is pressed */
uint16_t lr_battery_mv(void);
