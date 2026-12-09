/* libring.h -- the simple LibRing API for app code (main.c).
 * Built into the patch as stage 4 (patch/build.py --stage 4). The display timer interrupt calls
 * app_setup() once, then app_loop() once per frame (5 cell scans), while the app owns the screen.
 * Keep app_loop short (it runs in the display interrupt). No global/static variables: keep state in
 * lr_vars() (64 bytes of RAM, zeroed when the app starts).
 * The app draws into its own buffer (1 byte per column, bit 0 = top row): the stock UI can't show
 * through, and the stock screen timeout is held off while the app owns the screen.
 * Display: 25 x 7 dots (5 cells of 5 x 7), x = 0..24 left to right, y = 0..6 top to bottom. */
#pragma once
#include <stdint.h>

#define LR_W 25
#define LR_H 7
#define LR_VARS_SIZE 64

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

/* time, state, sensors */
uint32_t lr_frame(void);                     /* frames since the app started */
void    *lr_vars(void);                      /* LR_VARS_SIZE bytes of app RAM */
uint8_t *lr_cols(void);                      /* the app's screen: LR_W columns, bit 0 = top row */
int      lr_button(void);                    /* 1 while the touch button is touched */
uint16_t lr_battery_mv(void);
