/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef RAZERACCESSORY_DOCK_SESSION_H
#define RAZERACCESSORY_DOCK_SESSION_H

#include "razeraccessory_dock_state.h"
#include "razeraccessory_dock_settings.h"

#define RAZER_DOCK_POLL_TEXT_MAX 128

struct razer_dock_poll_target {
    struct razer_dock_token token;
    char serial[RAZER_DOCK_SERIAL_MAX + 1];
    u16 rate;
};

#define RAZER_DOCK_SETTING_TEXT_MAX 256
struct razer_dock_setting_target {
    struct razer_dock_token token;
    char serial[RAZER_DOCK_SERIAL_MAX + 1];
    enum razer_dock_setting_kind kind;
    struct razer_dock_setting_value value;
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
/* Pairing owner only, command mutex already held; requires VERIFYING phase and
 * the exact independent scan token. Caller checks boot-clock expiry again after.
 */
int razer_dock_session_pairing_identity_locked(struct hid_device *hdev, struct razer_dock_state *state, struct razer_dock_token token, u64 now_ms, const struct razer_dock_guard *guard, struct razer_dock_snapshot *identity);
int razer_dock_session_get_poll(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_snapshot *identity, u16 *rate);
int razer_dock_session_set_poll(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, const struct razer_dock_poll_target *target);

/* Same guarded header as polling, followed by a canonical decimal value vector.
 * The sysfs filename selects kind; arbitrary commands/models are not accepted.
 */
int razer_dock_parse_setting_target(enum razer_dock_setting_kind kind, const char *buf, size_t count, struct razer_dock_setting_target *target);
int razer_dock_session_get_setting(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, enum razer_dock_setting_kind kind, struct razer_dock_snapshot *identity, struct razer_dock_setting_value *value);
int razer_dock_session_set_setting(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, const struct razer_dock_setting_target *target);

#endif
