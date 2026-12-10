/* fluid.c -- water in the ring: particles with sub-pixel positions, pulled by the accelerometer,
 * kept apart (they slide off each other like water, not sand), drawn with grey levels over their
 * 4 nearest dots so they glide smoothly between dots; fast particles throw dim spray above the
 * surface. The SR08 idea (fluid_5x25.c) redone for the SR16's 25 x 7 grey screen.
 * Build + flash: cd SR16 && make flash APP=app/examples/fluid.c
 *
 * Units: positions in 1/256 dot (Q8), velocities in 1/64 dot per frame (Q6), ~27 frames/s.
 * 1 g ~ 8192 raw. Axes (measured 2026-12-08, mirrored screen): ring X runs along the finger
 * (screen top <-> bottom), ring Y along the long side (sign flipped), Z out of the screen (unused). */
#include "libring.h"

#define N         22          /* particles (6 B each in lr_vars) */
#define G_SHIFT   8           /* 1 g = 8192 raw -> 32 Q6 = 0.5 dot/frame^2 */
#define VMAX      60          /* < 1 dot/frame: particles never jump over each other */
#define FRICTION  64          /* v -= v / FRICTION each frame: higher = runnier (power of 2: no divide) */
#define SPRAY     24          /* speed (Q6) above which a particle throws spray */
#define R         256         /* particle size: 1 dot */
#define XMAX      ((LR_W - 1) * 256)
#define YMAX      ((LR_H - 1) * 256)

struct particle { int16_t x, y; int8_t vx, vy; };
struct vars { struct particle p[N]; int16_t gx, gy; };
_Static_assert(sizeof(struct vars) <= LR_VARS_SIZE, "too many particles for lr_vars()");

static inline __attribute__((always_inline)) int clamp(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }
static inline __attribute__((always_inline)) int iabs(int v) { return v < 0 ? -v : v; }
static inline __attribute__((always_inline)) int sgn(int v) { return v > 0 ? 1 : v < 0 ? -1 : 0; }

void app_setup(void) {
    struct vars *v = lr_vars();
    for (int i = 0; i < N; i++) {              /* a block of water in the middle */
        v->p[i].x = (int16_t)((7 + i % 11) * 256);
        v->p[i].y = (int16_t)((2 + i / 11) * 256);
    }
}

static void splat(int x, int y, int level) {   /* level shared by the 4 nearest dots */
    int ix = x >> 8, iy = y >> 8, fx = x & 255, fy = y & 255;
    lr_add(ix,     iy,     ((256 - fx) * (256 - fy) * level + 32768) >> 16);
    lr_add(ix + 1, iy,     (fx * (256 - fy) * level + 32768) >> 16);
    lr_add(ix,     iy + 1, ((256 - fx) * fy * level + 32768) >> 16);
    lr_add(ix + 1, iy + 1, (fx * fy * level + 32768) >> 16);
}

static void separate(struct particle *a, struct particle *b, int along_x, int d, int other, int first) {
    int s = sgn(d), h = (R - iabs(d) + 1) / 2 * s;
    int16_t *pa = along_x ? &a->x : &a->y, *pb = along_x ? &b->x : &b->y;
    int8_t *va = along_x ? &a->vx : &a->vy, *vb = along_x ? &b->vx : &b->vy;
    int lim = along_x ? XMAX : YMAX;
    *pa = (int16_t)clamp(*pa - h, 0, lim);
    *pb = (int16_t)clamp(*pb + h, 0, lim);
    if (first && (*vb - *va) * s < 0)          /* colliding: share the speed along the push */
        *va = *vb = (int8_t)((*va + *vb) / 2);
    /* stacked off-centre (or exactly): slide off sideways (water, not sand) */
    int t = other != 0 ? sgn(other) : ((unsigned)(a - b) ^ lr_frame()) & 1u ? 1 : -1;
    int sl = t * ((R - iabs(d)) / 4 + 8);
    int16_t *qa = along_x ? &a->y : &a->x, *qb = along_x ? &b->y : &b->x;
    int qlim = along_x ? YMAX : XMAX;
    *qa = (int16_t)clamp(*qa - sl, 0, qlim);
    *qb = (int16_t)clamp(*qb + sl, 0, qlim);
}

void app_loop(void) {
    struct vars *v = lr_vars();
    struct particle *p = v->p;
    int ax, ay, az;
    if (lr_accel(&ax, &ay, &az)) {             /* gravity along the screen, lightly smoothed */
        int gx = -ay / (1 << G_SHIFT), gy = ax / (1 << G_SHIFT);
        if (!lr_mirrored()) {
            gx = -gx;
            gy = -gy;
        }
        v->gx = (int16_t)((v->gx + gx) / 2);
        v->gy = (int16_t)((v->gy + gy) / 2);
    }
    for (int i = 0; i < N; i++) {              /* gravity, friction, move, bounce on the edges */
        int vx = p[i].vx + v->gx, vy = p[i].vy + v->gy;
        vx = clamp(vx - vx / FRICTION, -VMAX, VMAX);
        vy = clamp(vy - vy / FRICTION, -VMAX, VMAX);
        int x = p[i].x + vx * 4, y = p[i].y + vy * 4;
        if (x < 0 || x > XMAX)
            vx = -vx / 4;
        if (y < 0 || y > YMAX)
            vy = -vy / 4;
        p[i].x = (int16_t)clamp(x, 0, XMAX);
        p[i].y = (int16_t)clamp(y, 0, YMAX);
        p[i].vx = (int8_t)vx;
        p[i].vy = (int8_t)vy;
    }
    for (int it = 0; it < 2; it++)             /* overlapping particles: move apart */
        for (int i = 0; i < N; i++)
            for (int j = i + 1; j < N; j++) {
                int dx = p[j].x - p[i].x, dy = p[j].y - p[i].y;
                if ((unsigned)(dx + R - 1) > 2u * R - 2u || (unsigned)(dy + R - 1) > 2u * R - 2u)
                    continue;                  /* |dx| >= R or |dy| >= R: not touching */
                if (dx == 0 && dy == 0)
                    dx = 1;
                if (iabs(dx) >= iabs(dy))      /* push along the smaller overlap */
                    separate(&p[i], &p[j], 1, dx, dy, it == 0);
                else
                    separate(&p[i], &p[j], 0, dy, dx, it == 0);
            }
    lr_clear();
    for (int i = 0; i < N; i++)
        splat(p[i].x, p[i].y, 15);
    /* spray: fast particles throw a dim droplet "above" them (against gravity), flickering */
    int ux = -sgn(v->gx) * (iabs(v->gx) * 2 > iabs(v->gy)), uy = -sgn(v->gy) * (iabs(v->gy) * 2 > iabs(v->gx));
    for (int i = 0; i < N; i++) {
        int sp = iabs(p[i].vx) + iabs(p[i].vy);
        unsigned r = ((unsigned)i * 2654435761u + lr_frame() * 40503u) >> 24;  /* 0..255 */
        if (sp > SPRAY && r < 120u) {
            int up = 256 + (int)(r & 127u) * 3;        /* 1 to 2.5 dots above */
            int side = (int)(r & 63u) * 6 - 192;       /* +-0.75 dot */
            splat(p[i].x + ux * up + uy * side, p[i].y + uy * up + ux * side, 3 + (int)(r & 3u));
        }
    }
}
