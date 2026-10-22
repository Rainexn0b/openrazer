/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef RAZERACCESSORY_DOCK_SESSION_H
#define RAZERACCESSORY_DOCK_SESSION_H

#include "razeraccessory_dock_state.h"

#define RAZER_DOCK_POLL_TEXT_MAX 128

struct razer_dock_poll_target {
    struct razer_dock_token token;
    char serial[RAZER_DOCK_SERIAL_MAX + 1];
    u16 rate;
};

/* Strict versioned write contract: 1:instance:generation:1:00e8:SERIAL:RATE
 * (optional single trailing LF). No bare rate, token coercion or default rate.
 */
int razer_dock_parse_poll_target(const char *buf, size_t count, struct razer_dock_poll_target *target);

/* Caller owns control/HID/state lifetimes (sysfs active-reader protection in
 * the adapter). Pass the physical command mutex UNLOCKED. Capture/fence the
 * entry generation before waiting on it; serialize all identity/poll traffic
 * against accessory commands. Every exchange is guarded before/after I/O.
 * Verification is status/serial/status/serial/status, only for live slot 1 00e8.
 * This is NOT firmware atomicity: an unreported swap can still occur between
 * USB messages. Writes are not retried/rolled back if later identity/readback
 * fails. Such a failure is unconfirmed, never an applied/persistable success.
 * No probe, cleanup, notification worker, pairing or automatic caller is added.
 */
int razer_dock_session_identity(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_snapshot *identity);
int razer_dock_session_get_poll(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_snapshot *identity, u16 *rate);
int razer_dock_session_set_poll(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, const struct razer_dock_poll_target *target);

#endif
