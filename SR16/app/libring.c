/* libring.c -- display helpers. They draw into the app's own screen lr_screen()
 * (LR_W * LR_H bytes, grey level 0..15 per dot); the patch scans it onto the LEDs. */
#include "libring.h"
#include "font5x7.h"

uint8_t *lr_ink_ptr(void);                   /* in the patch: current ink level */

void lr_clear(void) {
    uint8_t *s = lr_screen();
    for (int i = 0; i < LR_W * LR_H; i++)
        s[i] = 0;
}

void lr_grey(int x, int y, int level) {
    if ((unsigned)x < LR_W && (unsigned)y < LR_H)
        lr_screen()[y * LR_W + x] = (uint8_t)(level < 0 ? 0 : level > LR_MAX ? LR_MAX : level);
}

int lr_get(int x, int y) {
    return ((unsigned)x < LR_W && (unsigned)y < LR_H) ? lr_screen()[y * LR_W + x] : 0;
}

void lr_ink(int level) {
    *lr_ink_ptr() = (uint8_t)(level < 0 ? 0 : level > LR_MAX ? LR_MAX : level);
}

void lr_pixel(int x, int y, int on) {
    lr_grey(x, y, on ? *lr_ink_ptr() : 0);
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

void lr_draw_frame(const uint8_t *p, int bits) {
    if (bits == 1) {
        lr_bitmap(p, LR_W);
        return;
    }
    uint8_t *s = lr_screen();
    for (int i = 0; i < LR_W * LR_H; i++)
        s[i] = (uint8_t)(p[i >> 1] >> ((i & 1) * 4) & 15u);
}

uint8_t *lr_anim_state(void);                /* in the patch: [0] frame index, [1] frames left */

void lr_anim(const uint8_t *data, const uint8_t *delay, int frames, int bits) {
    uint8_t *st = lr_anim_state();
    if (st[1]) {
        st[1]--;
        return;
    }
    if (st[0] >= frames)
        st[0] = 0;
    lr_draw_frame(data + st[0] * (bits == 1 ? LR_W : 88), bits);
    st[1] = (uint8_t)(delay[st[0]] - 1u);
    st[0]++;
}

void lr_bitmap(const uint8_t *cols, int n) {
    for (int x = 0; x < n && x < LR_W; x++)
        put_col(x, cols[x]);
}
/* lr_frame, lr_vars, lr_screen, lr_ink_ptr, lr_anim_state, lr_button, lr_battery_mv: in the patch */
