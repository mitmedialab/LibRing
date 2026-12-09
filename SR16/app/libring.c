/* libring.c -- display helpers. They draw into the app's own screen (grey level 0..15 per dot,
 * packed 2 dots per byte: dot i = y * LR_W + x in byte i / 2, low nibble first); the patch scans it
 * onto the LEDs. */
#include "libring.h"
#include "font5x7.h"

uint8_t *lr_ink_ptr(void);                   /* in the patch: current ink level */
uint8_t *lr_screen4(void);                   /* in the patch: the packed screen (88 bytes) */
#define SCREEN_BYTES ((LR_W * LR_H + 1) / 2)

void lr_clear(void) {
    uint8_t *s = lr_screen4();
    for (int i = 0; i < SCREEN_BYTES; i++)
        s[i] = 0;
}

void lr_grey(int x, int y, int level) {
    if ((unsigned)x < LR_W && (unsigned)y < LR_H) {
        unsigned i = (unsigned)(y * LR_W + x), sh = (i & 1u) * 4u;
        uint8_t *b = &lr_screen4()[i >> 1];
        unsigned v = (unsigned)(level < 0 ? 0 : level > LR_MAX ? LR_MAX : level);
        *b = (uint8_t)((*b & ~(15u << sh)) | v << sh);
    }
}

int lr_get(int x, int y) {
    if ((unsigned)x >= LR_W || (unsigned)y >= LR_H)
        return 0;
    unsigned i = (unsigned)(y * LR_W + x);
    return lr_screen4()[i >> 1] >> ((i & 1u) * 4u) & 15;
}

void lr_add(int x, int y, int level) {
    lr_grey(x, y, lr_get(x, y) + level);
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
    uint8_t *s = lr_screen4();
    for (int i = 0; i < SCREEN_BYTES; i++)
        s[i] = p[i];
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

/* One delta+RLE frame (tools/gif2ring.py delta_rle): XORed onto the screen (apply) or skipped.
 * 1 bit: XOR bytes are columns (bit y = dot y toggles 0 <-> 15); 4 bits: packed screen bytes. */
static const uint8_t *anim_delta(const uint8_t *p, int bits, int apply) {
    int n = bits == 1 ? LR_W : SCREEN_BYTES, i = 0;
    uint8_t *s = lr_screen4();
    while (i < n) {
        unsigned t = *p++;
        if (t < 0x80u) {
            i += (int)t + 1;
            continue;
        }
        for (unsigned k = (t & 0x7Fu) + 1u; k; k--, i++) {
            unsigned d = *p++;
            if (!apply)
                continue;
            if (bits == 1) {
                for (int y = 0; y < LR_H; y++)
                    if (d >> y & 1u)
                        lr_grey(i, y, lr_get(i, y) ^ LR_MAX);
            } else {
                s[i] ^= (uint8_t)d;
            }
        }
    }
    return p;
}

void lr_anim_rle(const uint8_t *data, const uint8_t *delay, int frames, int bits) {
    uint8_t *st = lr_anim_state();
    if (st[1]) {
        st[1]--;
        return;
    }
    if (st[0] >= frames)
        st[0] = 0;
    if (st[0] == 0)
        lr_clear();                          /* frame 0 = delta from a blank screen */
    const uint8_t *p = data;
    for (int k = 0; k < st[0]; k++)          /* find frame st[0] (no table: saves flash) */
        p = anim_delta(p, bits, 0);
    anim_delta(p, bits, 1);
    st[1] = (uint8_t)(delay[st[0]] - 1u);
    st[0]++;
}

void lr_bitmap(const uint8_t *cols, int n) {
    for (int x = 0; x < n && x < LR_W; x++)
        put_col(x, cols[x]);
}
/* lr_frame, lr_vars, lr_screen4, lr_ink_ptr, lr_anim_state, lr_accel, lr_button, lr_battery_mv: in the patch */
