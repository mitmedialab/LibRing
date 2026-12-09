/* libring.c -- display helpers. They draw into the app's own screen buffer lr_cols()
 * (LR_W bytes, one per column, bit 0 = top row); the patch scans it onto the LEDs. */
#include "libring.h"
#include "font5x7.h"

void lr_clear(void) {
    uint8_t *c = lr_cols();
    for (int x = 0; x < LR_W; x++)
        c[x] = 0;
}

void lr_pixel(int x, int y, int on) {
    if ((unsigned)x < LR_W && (unsigned)y < LR_H) {
        uint8_t *c = lr_cols();
        if (on)
            c[x] |= (uint8_t)(1u << y);
        else
            c[x] &= (uint8_t)~(1u << y);
    }
}

static void put_col(int x, uint8_t bits) {
    if ((unsigned)x < LR_W)
        lr_cols()[x] = bits & 0x7Fu;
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
/* lr_frame, lr_vars, lr_cols, lr_button, lr_battery_mv: in patch/sr16_patch255.c (patch state) */
