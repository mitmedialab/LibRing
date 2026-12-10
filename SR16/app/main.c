/* main.c -- your ring app. Build + flash: cd SR16 && make flash   (make flash GIF=my.gif)
 * With frames in anim.h (make GIF=...): plays the animation. Without: "LibRing" scrolls once,
 * then a grey ramp (levels 0..15) for 3 s, again and again. */
#include "libring.h"
#include "anim.h"

struct vars {                                 /* app state lives here (no static variables) */
    int scroll;
    int ramp;                                 /* frames left showing the ramp */
};

void app_setup(void) {
    lr_clear();
}

void app_loop(void) {
#if ANIM_FRAMES
#if ANIM_RLE
    lr_anim_rle(anim_data, anim_delay, ANIM_FRAMES, ANIM_BITS);
#else
    lr_anim(anim_data, anim_delay, ANIM_FRAMES, ANIM_BITS);
#endif
    return;
#endif
    struct vars *v = lr_vars();
    if (v->ramp) {
        if (--v->ramp == 0)
            v->scroll = 0;
        return;
    }
    if (lr_frame() % 4u)                      /* one column every 4 frames (~27 frames/s) */
        return;
    lr_clear();
    lr_text(LR_W - v->scroll, "LibRing");
    if (++v->scroll > LR_W + lr_text_width("LibRing")) {
        for (int x = 0; x < LR_W; x++)        /* ramp: 16 levels over the 25 columns */
            for (int y = 0; y < LR_H; y++)
                lr_grey(x, y, x * LR_MAX / (LR_W - 1));
        v->ramp = 80;                         /* ~3 s */
    }
}
