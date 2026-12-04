/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef RAZERACCESSORY_DOCK_H
#define RAZERACCESSORY_DOCK_H

#include <linux/types.h>

struct hid_device;
struct mutex;
struct razer_report;

#define RAZER_DOCK_MOUSE_TRANSACTION 0x1F
#define RAZER_DOCK_STATUS_TRANSACTION 0x3F
#define RAZER_DOCK_MOUSE_WAIT_US 31000
#define RAZER_DOCK_MAX_SLOTS 26
#define RAZER_DOCK_SERIAL_MAX 22
#define RAZER_DOCK_NOTIFICATION_MAX 16
#define RAZER_DOCK_NEARBY_MAX 6

struct razer_dock_nearby {
    bool complete;
    u8 count;
    u16 pids[RAZER_DOCK_NEARBY_MAX];
};

enum razer_dock_channel {
    RAZER_DOCK_MOUSE,
    RAZER_DOCK_STATUS,
    RAZER_DOCK_PAIRING_STATUS, /* Restricted to 00/86, not a general FF route. */
};

enum razer_dock_poll_family {
    RAZER_DOCK_POLL_HYPER,
    RAZER_DOCK_POLL_PLAIN,
};

struct razer_dock_guard {
    int (*check)(void *context);
    void *context;
};

enum razer_dock_link {
    RAZER_DOCK_LINK_UNKNOWN = -1,
    RAZER_DOCK_LINK_DOWN,
    RAZER_DOCK_LINK_UP,
};

struct razer_dock_slot {
    bool available;
    u16 pid; /* Preserve stored/offline and empty 0xffff identities as inventory. */
};

struct razer_dock_slots {
    u8 count;
    struct razer_dock_slot slots[RAZER_DOCK_MAX_SLOTS];
};

enum razer_dock_event_type {
    RAZER_DOCK_EVENT_LINK = 1,
    RAZER_DOCK_EVENT_DPI,
};

struct razer_dock_event {
    enum razer_dock_event_type type;
    union {
        enum razer_dock_link link;
        struct {
            u16 x, y;
        } dpi;
    } value;
};

/* Internal protocol core, not a sysfs/device-discovery API or identity authority.
 * Pass the physical dock's existing command mutex UNLOCKED; helpers acquire it
 * and keep polling ACK/readback/fallback in one critical section. The lifecycle
 * owner must fence the route/identity across the whole operation. Identity probes
 * may use slots/serial; settings require a validated live slot-1 Naga generation.
 * No function scans, pairs, registers, caches, or advertises a capability.
 * Reply validation is strict, unlike legacy direct/accessory command policy.
 * Decoders alone do not check correlation/CRC: use them only on a validated reply.
 */
int razer_dock_validate_reply(const struct razer_report *request, const struct razer_report *response, size_t minimum);
int razer_dock_exchange(struct hid_device *hdev, struct mutex *lock, enum razer_dock_channel channel, const struct razer_report *request, struct razer_report *response, size_t minimum);
int razer_dock_decode_slots(const struct razer_report *response, struct razer_dock_slots *slots);
int razer_dock_decode_serial(const struct razer_report *response, char *serial, size_t capacity);
int razer_dock_decode_poll_rate(const struct razer_report *response, enum razer_dock_poll_family family, u16 *rate);
/* 1 = recognized event, 0 = unrelated, negative = malformed. Output is unchanged
 * on zero/error. Decoded DPI alone establishes neither model nor live identity.
 */
int razer_dock_decode_notification(const u8 *data, size_t size, struct razer_dock_event *event);
int razer_dock_decode_nearby(const u8 *data, size_t size, struct razer_dock_nearby *nearby);
int razer_dock_query_slots(struct hid_device *hdev, struct mutex *lock, struct razer_dock_slots *slots);
int razer_dock_get_mouse_serial(struct hid_device *hdev, struct mutex *lock, char *serial, size_t capacity);
int razer_dock_get_poll_rate(struct hid_device *hdev, struct mutex *lock, u16 *rate);
int razer_dock_set_poll_rate(struct hid_device *hdev, struct mutex *lock, u16 rate);

/* Internal composable variants: caller MUST hold the same physical command
 * mutex used by accessory I/O for the entire operation. These do not establish
 * identity/lifetime authority; existing locking wrappers above retain policy.
 */
/* Optional guard runs before AND after every exchange, including fallback and
 * write readback. NULL retains the old internal protocol-only policy.
 */
int razer_dock_exchange_locked(struct hid_device *hdev, enum razer_dock_channel channel, const struct razer_report *request, struct razer_report *response, size_t minimum, bool *unsupported, const struct razer_dock_guard *guard);
/* Validated device BUSY is distinguished from a USB -EBUSY. Internal pairing
 * callers hold the physical command mutex and supply a lifetime/scan guard.
 */
int razer_dock_pairing_status_locked(struct hid_device *hdev, const struct razer_dock_guard *guard, bool *complete);
int razer_dock_get_poll_rate_locked(struct hid_device *hdev, u16 *rate, const struct razer_dock_guard *guard);
int razer_dock_set_poll_rate_locked(struct hid_device *hdev, u16 rate, const struct razer_dock_guard *guard);
bool razer_dock_poll_rate_supported(u16 rate);

#endif
