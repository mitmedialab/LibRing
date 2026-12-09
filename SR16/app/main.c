/* main.c -- your ring app. Build: cd ../patch && python3 build.py --stage 4
 * "LibRing" is 35 columns wide and the screen 25: it scrolls. */
#include "libring.h"

struct vars {                                 /* app state lives here (no static variables) */
    int scroll;
};

void app_setup(void) {
    lr_clear();
}

void app_loop(void) {
    struct vars *v = lr_vars();
    if (lr_frame() % 4u)                      /* one column every 4 frames (~27 frames/s) */
        return;
    lr_clear();
    lr_text(LR_W - v->scroll, "LibRing");
    if (++v->scroll > LR_W + lr_text_width("LibRing"))
        v->scroll = 0;
}
