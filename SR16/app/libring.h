/* libring.h -- the simple LibRing API for app code (main.c).
 * Built into the patch as stage 4 (patch/build.py --stage 4). The display timer interrupt calls
 * app_setup() once, then app_loop() once per frame (~27 frames/s), while the app owns the screen.
 * Keep app_loop short (it runs in the display interrupt). No global/static variables: keep state in
 * lr_vars() (LR_VARS_SIZE bytes of RAM, zeroed when the app starts).
 * Display: 25 x 7 dots (5 cells of 5 x 7), x = 0..24 left to right, y = 0..6 top to bottom,
 * 16 grey levels per dot (0 = off, 15 = full). The app draws into its own buffer: the stock UI can't
 * show through, and the stock screen timeout is held off while the app owns the screen.
 * A long press (~1.5 s) gives the screen back to the stock UI. */
#pragma once
#include <stdint.h>

#define LR_W 25
#define LR_H 7
#define LR_MAX 15                            /* brightest grey level */
#define LR_VARS_SIZE 60

/* constant data (fonts, animations) that may sit in sector 47: use it for big const arrays */
#define LR_DATA __attribute__((section(".appdata"), aligned(4)))

/* app entry points (write them in main.c) */
void app_setup(void);
void app_loop(void);

/* display */
void lr_clear(void);
void lr_grey(int x, int y, int level);       /* level 0..15 (clipped) */
int  lr_get(int x, int y);                   /* level at x, y (0 outside the screen) */
void lr_pixel(int x, int y, int on);         /* on -> current ink level, off -> 0 */
void lr_ink(int level);                      /* level used by lr_pixel / text / bitmaps (default 15) */
int  lr_char(int x, char c);                 /* draws one 5x7 glyph at column x; returns x + 5 */
int  lr_text(int x, const char *s);          /* draws a string from column x; returns the end column */
int  lr_text_width(const char *s);           /* 5 columns per character */
void lr_bitmap(const uint8_t *cols, int n);  /* n columns, bit 0 = top row (same format as the font) */
void lr_draw_frame(const uint8_t *p, int bits);  /* bits 1: 25 columns (bit 0 = top row);
                                                  * bits 4: 88 bytes, 2 dots/byte, row by row, low nibble first */
void lr_anim(const uint8_t *data, const uint8_t *delay, int frames, int bits);
                                             /* call from app_loop: plays the frames in a loop
                                              * (tools/gif2ring.py writes them into anim.h) */

/* time, state, sensors */
uint32_t lr_frame(void);                     /* frames since the app started */
void    *lr_vars(void);                      /* LR_VARS_SIZE bytes of app RAM */
uint8_t *lr_screen(void);                    /* the app's screen: LR_W * LR_H levels, [y * LR_W + x] */
int      lr_button(void);                    /* 1 while the touch button is touched */
uint16_t lr_battery_mv(void);
