/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef RAZERACCESSORY_DOCK_PAIRING_H
#define RAZERACCESSORY_DOCK_PAIRING_H

#include "razeraccessory_dock.h"
#include "razeraccessory_dock_state.h"

/* 1 recognized, 0 unrelated, negative malformed. Preserve output on rejection.
 * The characterized fields identify MODEL PIDs, never individual mouse serials.
 * Duplicate entries are retained so the coordinator can reject ambiguity.
 */
int razer_dock_decode_nearby(const u8 *data, size_t size, struct razer_dock_nearby *nearby);
int razer_dock_pairing_empty(const struct razer_dock_slots *slots);
int razer_dock_parse_pairing_request(const char *buf, size_t count, bool select, struct razer_dock_token *token);

/* INTERNAL primitives only: no sysfs, automatic caller, scan timer, cached
 * authorization, replacement, unpair, retry or success claim. Caller holds the
 * physical command mutex throughout inventory + mutation and supplies a fresh
 * scan/lifetime guard. Results must be generation/expiry-bound by that owner.
 * Acknowledged pair is not success: verify slot/PID/stable serial separately.
 */
int razer_dock_pairing_scan_locked(struct hid_device *hdev, const struct razer_dock_guard *guard);
int razer_dock_pairing_select_locked(struct hid_device *hdev, const struct razer_dock_guard *guard, const struct razer_dock_nearby *nearby, bool isolated);

/* Explicit internal sessions, not advertised/started by ordinary probe or daemon.
 * Hold caller-owned HID/state references; these acquire the physical command
 * mutex. Reads/status polling are bounded; each mutation is transmitted once.
 * All outputs remain unchanged on error. Failure can follow a physical change.
 */
int razer_dock_pairing_scan(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_token expected, struct razer_dock_token *started);
int razer_dock_pairing_select(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_token token, bool isolated, struct razer_dock_snapshot *identity);
int razer_dock_pairing_reconcile(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_token token, bool *empty, struct razer_dock_snapshot *identity);

#endif
