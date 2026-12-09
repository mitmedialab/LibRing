/* main.c -- your ring app. Edit this file, then: cd ../patch && make flash (planned).
 * "LibRing" is 35 columns wide and the screen 25: it scrolls. */
#include "libring.h"

static int scroll;
static uint32_t next;

void app_setup(void) {
    lr_display_take();
}

void app_loop(void) {
    if (lr_millis() < next)
        return;
    next = lr_millis() + 80;                  /* 12.5 columns per second */
    lr_clear();
    lr_text(LR_W - scroll, "LibRing");
    if (++scroll > LR_W + lr_text_width("LibRing"))
        scroll = 0;
}
