/* libring.c -- display helpers over the stock framebuffer (see re/display.md).
 * Framebuffer: 175 bytes at 0x20002C9C, 1 byte per dot, fb[row*25 + cell*5 + col] = fb[y*25 + x]. */
#include "libring.h"
#include "font5x7.h"

#define FB ((volatile uint8_t *)0x20002C9Cu)

void lr_clear(void) {
    for (int i = 0; i < LR_W * LR_H; i++)
        FB[i] = 0;
}

void lr_pixel(int x, int y, int on) {
    if ((unsigned)x < LR_W && (unsigned)y < LR_H)
        FB[y * LR_W + x] = on ? 1u : 0u;
}

static void put_col(int x, uint8_t bits) {
    for (int y = 0; y < LR_H; y++)
        lr_pixel(x, y, bits >> y & 1);
}

int lr_char(int x, char c) {
    if (c < FONT_FIRST || c > FONT_LAST)
        c = '?';
    const uint8_t *g = font5x7[c - FONT_FIRST];
    for (int i = 0; i < 5; i++)
        put_col(x + i, g[i]);
    return x + 5;
}

int lr_text(int x, const char *s) {
    while (*s)
        x = lr_char(x, *s++);
    return x;
}

int lr_text_width(const char *s) {
    int n = 0;
    while (*s++)
        n += 5;
    return n;
}

void lr_bitmap(const uint8_t *cols, int n) {
    for (int x = 0; x < n && x < LR_W; x++)
        put_col(x, cols[x]);
}
/* lr_frame, lr_vars, lr_button, lr_battery_mv: in patch/sr16_patch255.c (they need the patch state) */
