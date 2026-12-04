/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef RAZERACCESSORY_DOCK_STATE_H
#define RAZERACCESSORY_DOCK_STATE_H

#include "razeraccessory_dock.h"

struct usb_device;
struct razer_dock_state;

enum razer_dock_interface {
    RAZER_DOCK_INTERFACE_NONE,
    RAZER_DOCK_INTERFACE_CONTROL,
    RAZER_DOCK_INTERFACE_NOTIFICATION,
};

enum razer_dock_interface razer_dock_interface_role(struct hid_device *hdev);

struct razer_dock_token {
    u64 instance;
    u64 generation;
};

enum razer_dock_pairing_phase {
    RAZER_DOCK_PAIR_IDLE,
    RAZER_DOCK_PAIR_SCANNING,
    RAZER_DOCK_PAIR_RESULTS,
    RAZER_DOCK_PAIR_SELECTING,
    RAZER_DOCK_PAIR_VERIFYING,
    RAZER_DOCK_PAIR_VERIFIED,
    RAZER_DOCK_PAIR_UNCERTAIN,
};

struct razer_dock_pairing_snapshot {
    struct razer_dock_token token; /* Independent pairing generation, same instance. */
    enum razer_dock_pairing_phase phase;
    struct razer_dock_nearby nearby;
    u64 deadline_ms;
    bool announcement_started;
};

struct razer_dock_snapshot {
    struct razer_dock_token token;
    bool active;
    enum razer_dock_link link;
    bool identity_valid;
    u16 pid;
    char serial[RAZER_DOCK_SERIAL_MAX + 1];
    bool dpi_valid;
    u16 dpi_x, dpi_y;
    u64 dpi_sequence;
};

enum razer_dock_change {
    RAZER_DOCK_CHANGE_LINK = 1,
    RAZER_DOCK_CHANGE_IDENTITY = 2,
    RAZER_DOCK_CHANGE_DPI = 4,
    RAZER_DOCK_CHANGE_ALL = 7,
};

/* Internal ownership, attached by the accessory probe. get/put own one reference per
 * interface; the registry owns no extra reference. Each object pins its USB
 * parent, never borrows or overwrites USB-parent driver data. Final put unlinks
 * under the registry mutex, then drains work OUTSIDE that mutex before freeing.
 * All calls require a live caller-owned reference. Quiesce producers before put.
 */
struct razer_dock_state *razer_dock_state_get(struct usb_device *usb);
void razer_dock_state_put(struct razer_dock_state *state);

/* Exclusive control subscription pins hdev until unbind/work drain. The caller
 * must unbind before removing its attributes/HID resources or dropping its ref.
 * notify runs in work context, may take a passive snapshot, but must not call
 * bind/unbind/put (which drain it). It must not perform RF commands or mutate a
 * snapshot as if it were current: every delayed action needs a fresh token check.
 * Bind only AFTER publication; no sysfs names are assumed by this core.
 */
typedef void (*razer_dock_notify_fn)(struct hid_device *, const struct razer_dock_snapshot *, unsigned int);
int razer_dock_state_bind(struct razer_dock_state *state, struct hid_device *hdev, razer_dock_notify_fn notify);
int razer_dock_state_unbind(struct razer_dock_state *state, struct hid_device *hdev);
void razer_dock_state_snapshot(struct razer_dock_state *state, struct razer_dock_snapshot *snapshot);

/* Exclusive interrupt producer. Clear this gate before closing/stopping HID;
 * keep the interface's state reference until callbacks have drained. The core
 * pins the source HID while bound. Source report checks ownership and updates
 * atomically, so a retiring callback cannot revive a cache after source unbind.
 */
int razer_dock_state_source_bind(struct razer_dock_state *state, struct hid_device *hdev);
int razer_dock_state_source_unbind(struct razer_dock_state *state, struct hid_device *hdev);
int razer_dock_state_source_report(struct razer_dock_state *state, struct hid_device *hdev, const u8 *data, size_t size);

/* Input-safe, no sleeping/I/O. Capture a token BEFORE decoding/deferring a report;
 * a stale report cannot change a replacement generation. Return 1 on a change,
 * 0 on a duplicate/unrelated report, negative on rejection. Invalidating an I/O
 * observation means UNKNOWN, not a confirmed DOWN. Link transitions and identity
 * replacement clear cached DPI and retire old tokens, even for the same serial.
 */
int razer_dock_state_report(struct razer_dock_state *state, struct razer_dock_token token, const u8 *data, size_t size);
int razer_dock_state_invalidate(struct razer_dock_state *state, struct razer_dock_token token);

/* Caller supplies already correlated/CRC-validated replies in actual query
 * order: slots, mouse serial, slots. No USB is performed here. Only matching live
 * slot-1 Naga 00e8 plus a valid serial can establish identity. Other slots remain
 * inventory-only. A current parse/identity failure retires the old observation
 * as UNKNOWN; a stale failure cannot clear a replacement generation. The adapter
 * must also invalidate failed USB queries that never reach confirm. Output
 * changes only on successful commit.
 * Matching PID inventories cannot detect an unreported same-model replacement
 * between USB queries. This host observation is not firmware-atomic identity;
 * the future adapter still needs serial stability and post-I/O verification.
 */
int razer_dock_state_confirm(struct razer_dock_state *state, struct razer_dock_token token, const struct razer_report *before, const struct razer_report *serial, const struct razer_report *after, struct razer_dock_snapshot *confirmed);

/* Instantaneous check, NOT a lease/lock across USB. A future settings adapter
 * must fence both sides of I/O and verify current identity/readback; a successful
 * check alone does not authorize a later request or provide firmware atomicity.
 */
int razer_dock_state_check(struct razer_dock_state *state, struct razer_dock_token token);
/* Live-query gate, also requiring this control owner and a notification source.
 * Unknown may be verified; explicit DOWN cannot trigger a mouse query.
 */
int razer_dock_state_route_check(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token token);

/* Explicit pairing owner. All transitions/checks are input-safe bookkeeping.
 * Caller owns the control command mutex for complete operation sequences; IRQ
 * reports update only the matching source's current scan. No timer performs I/O.
 * now_ms is a monotonic boot clock including suspend, never caller-provided text.
 */
void razer_dock_state_pairing_snapshot(struct razer_dock_state *state, u64 now_ms, struct razer_dock_pairing_snapshot *snapshot);
void razer_dock_state_pairing_status(struct razer_dock_state *state, u64 now_ms, struct razer_dock_pairing_snapshot *pairing, struct razer_dock_snapshot *identity);
int razer_dock_state_pairing_check(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token token, u64 now_ms);
/* Raw producer captures the independent scan token BEFORE decoding. */
int razer_dock_state_pairing_source_report(struct razer_dock_state *state, struct hid_device *hdev, const u8 *data, size_t size);
/* Immediate, already decoded input only; never store/defer and later call this. */
int razer_dock_state_pairing_report(struct razer_dock_state *state, struct hid_device *hdev, const struct razer_dock_nearby *nearby);
int razer_dock_state_pairing_begin(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token expected, u64 now_ms, struct razer_dock_token *token);
int razer_dock_state_pairing_phase(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token token, u64 now_ms, enum razer_dock_pairing_phase phase);
int razer_dock_state_pairing_reconciled(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token token, bool empty);

#endif
