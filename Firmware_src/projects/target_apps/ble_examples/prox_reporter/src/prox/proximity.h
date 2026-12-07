// Ring-to-ring RSSI ("proximity"), see proximity.c
#ifndef _PROXIMITY_H_
#define _PROXIMITY_H_

#include <stdbool.h>
#include <stdint.h>
#include "gapm_task.h"

/// Report: [PROX_FORMAT_2 | peer count, air-operation errors, report number, then per
/// peer: ID (2 bytes, little endian), mean RSSI (dBm, int8), number of advertisements
/// heard] (since the previous report).
/// ID: model (bits 12-15, PROX_MODEL_*, from the name) | the low 12 bits of the ring's
/// address (= XXX in LibRing_SR08_XXX). Older firmware: [count (no flag), errors,
/// number, then per peer: last byte of the address, RSSI, count].
#define PROX_MAX_PEERS   16
#define PROX_REPORT_LEN  (3 + 4 * PROX_MAX_PEERS)
#define PROX_FORMAT_2    0x80
#define PROX_MODEL_OTHER 0  // LibRing_XX (older firmware), name XX = last address byte
#define PROX_MODEL_SR08  1  // LibRing_SR08_XXX
#define PROX_MODEL_SY01  2  // LibRing_SY01_XXX

/// Client subscribed / unsubscribed (Proximity characteristic CCCD)
void prox_enable(bool enable);

/// Link lost: stops the measurement. Returns true when advertising must wait for the
/// end of the current air operation (prox then restarts it), false when the caller
/// can restart advertising itself.
bool prox_on_disconnect(void);

/// Callbacks (user_callback_config.h)
void prox_on_adv_report(struct gapm_adv_report_ind const *param);
void prox_on_air_op_complete(uint8_t status);

#endif // _PROXIMITY_H_
