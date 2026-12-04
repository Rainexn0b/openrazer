// SPDX-License-Identifier: GPL-2.0-or-later
/* Internal Dock Pro ownership/observation core. No relay settings authorization. */

#include <linux/err.h>
#include <linux/hid.h>
#include <linux/kref.h>
#include <linux/list.h>
#include <linux/mutex.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/usb/input.h>
#include <linux/workqueue.h>

#include "razercommon.h"
#include "razeraccessory_driver.h"
#include "razeraccessory_dock_state.h"

struct razer_dock_state {
    struct list_head entry;
    struct kref ref;
    struct usb_device *usb;
    spinlock_t lock;
    struct razer_dock_snapshot snapshot;
    struct razer_dock_pairing_snapshot pairing;
    unsigned int pending;
    struct work_struct work;
    /* lifecycle -> notify -> spin; worker never takes lifecycle or registry. */
    struct mutex lifecycle;
    struct mutex notify_lock;
    struct hid_device *control;
    struct hid_device *source;
    razer_dock_notify_fn notify;
};

static LIST_HEAD(razer_dock_states);
static DEFINE_MUTEX(razer_dock_states_lock);
static u64 razer_dock_next_instance;

enum razer_dock_interface razer_dock_interface_role(struct hid_device *hdev)
{
    struct usb_device *usb;
    struct usb_interface *intf;
    struct usb_host_interface *alt;

    if (!hdev || hdev->bus != BUS_USB || !hdev->dev.parent || !hdev->dev.parent->parent)
        return RAZER_DOCK_INTERFACE_NONE;
    usb = hid_to_usb_dev(hdev);
    if (le16_to_cpu(usb->descriptor.idVendor) != USB_VENDOR_ID_RAZER ||
        le16_to_cpu(usb->descriptor.idProduct) != USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO)
        return RAZER_DOCK_INTERFACE_NONE;
    intf = to_usb_interface(hdev->dev.parent);
    alt = intf->cur_altsetting;
    if (!alt)
        return RAZER_DOCK_INTERFACE_NONE;
    if (alt->desc.bInterfaceNumber == 0 && alt->desc.bInterfaceProtocol == USB_INTERFACE_PROTOCOL_MOUSE)
        return RAZER_DOCK_INTERFACE_CONTROL;
    /* Reference route: interface 1, interrupt IN 0x82. Do not broadly claim
     * siblings or keyboard passthrough interface 2 based on the PID alone.
     */
    if (alt->desc.bInterfaceNumber == 1 && alt->desc.bNumEndpoints == 1 && alt->endpoint &&
        alt->endpoint[0].desc.bEndpointAddress == 0x82 && usb_endpoint_is_int_in(&alt->endpoint[0].desc))
        return RAZER_DOCK_INTERFACE_NOTIFICATION;
    return RAZER_DOCK_INTERFACE_NONE;
}

static void razer_dock_state_work(struct work_struct *work)
{
    struct razer_dock_state *state = container_of(work, struct razer_dock_state, work);
    struct razer_dock_snapshot snapshot;
    unsigned long flags;
    unsigned int pending;

    mutex_lock(&state->notify_lock);
    spin_lock_irqsave(&state->lock, flags);
    snapshot = state->snapshot;
    pending = state->pending;
    state->pending = 0;
    spin_unlock_irqrestore(&state->lock, flags);
    if (snapshot.active && pending && state->control && state->notify)
        state->notify(state->control, &snapshot, pending);
    mutex_unlock(&state->notify_lock);
}

/* lock held: queue before releasing it so unbind closes the producer gate before
 * cancel_work_sync. Work lifetime is covered by the final reference's drain.
 */
static void razer_dock_state_changed(struct razer_dock_state *state, unsigned int changes)
{
    if (state->snapshot.active) {
        state->pending |= changes;
        schedule_work(&state->work);
    }
}

static int razer_dock_state_retire(struct razer_dock_state *state)
{
    struct razer_dock_snapshot *snapshot = &state->snapshot;

    /* Never wrap a token into authority for old work. A saturated object stays
     * unusable, including across a control rebind; final put allows a fresh one.
     */
    if (snapshot->token.generation != U64_MAX)
        ++snapshot->token.generation;
    snapshot->link = RAZER_DOCK_LINK_UNKNOWN;
    snapshot->identity_valid = false;
    snapshot->pid = 0;
    memset(snapshot->serial, 0, sizeof(snapshot->serial));
    snapshot->dpi_valid = false;
    snapshot->dpi_x = snapshot->dpi_y = 0;
    snapshot->dpi_sequence = 0;
    if (snapshot->token.generation == U64_MAX) {
        snapshot->active = false;
        return -EOVERFLOW;
    }
    return 0;
}

static int razer_dock_state_current(struct razer_dock_state *state, struct razer_dock_token token)
{
    if (state->snapshot.token.generation == U64_MAX)
        return -EOVERFLOW;
    if (!state->snapshot.active)
        return -ENODEV;
    if (token.instance != state->snapshot.token.instance || token.generation != state->snapshot.token.generation)
        return -ESTALE;
    return 0;
}

static void razer_dock_pairing_retire(struct razer_dock_state *state)
{
    if (state->pairing.token.generation != U64_MAX)
        ++state->pairing.token.generation;
    state->pairing.phase = state->pairing.phase == RAZER_DOCK_PAIR_IDLE ? RAZER_DOCK_PAIR_IDLE : RAZER_DOCK_PAIR_UNCERTAIN;
    memset(&state->pairing.nearby, 0, sizeof(state->pairing.nearby));
    state->pairing.announcement_started = false;
}

struct razer_dock_state *razer_dock_state_get(struct usb_device *usb)
{
    struct razer_dock_state *state;

    if (!usb || le16_to_cpu(usb->descriptor.idVendor) != USB_VENDOR_ID_RAZER ||
        le16_to_cpu(usb->descriptor.idProduct) != USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO)
        return ERR_PTR(-ENODEV);

    mutex_lock(&razer_dock_states_lock);
    list_for_each_entry(state, &razer_dock_states, entry) {
        if (state->usb == usb) {
            kref_get(&state->ref);
            mutex_unlock(&razer_dock_states_lock);
            return state;
        }
    }
    if (razer_dock_next_instance == U64_MAX) {
        mutex_unlock(&razer_dock_states_lock);
        return ERR_PTR(-EOVERFLOW);
    }
    state = kzalloc(sizeof(*state), GFP_KERNEL);
    if (!state) {
        mutex_unlock(&razer_dock_states_lock);
        return ERR_PTR(-ENOMEM);
    }
    kref_init(&state->ref);
    state->usb = usb_get_dev(usb);
    spin_lock_init(&state->lock);
    mutex_init(&state->lifecycle);
    mutex_init(&state->notify_lock);
    INIT_WORK(&state->work, razer_dock_state_work);
    state->snapshot.token.instance = ++razer_dock_next_instance;
    state->pairing.token.instance = state->snapshot.token.instance;
    state->pairing.token.generation = 1;
    state->snapshot.link = RAZER_DOCK_LINK_UNKNOWN;
    list_add(&state->entry, &razer_dock_states);
    mutex_unlock(&razer_dock_states_lock);
    return state;
}

/* Only unlinks, under registry lock. Blocking teardown belongs outside it. */
static void razer_dock_state_unlink(struct kref *ref)
{
    struct razer_dock_state *state = container_of(ref, struct razer_dock_state, ref);

    list_del(&state->entry);
}

/* lifecycle held. Invalidate BEFORE waiting on the worker/notification callback.
 * No worker takes lifecycle, so cancellation cannot deadlock on its own lock.
 */
static void razer_dock_state_unbind_locked(struct razer_dock_state *state)
{
    struct hid_device *control = state->control;
    unsigned long flags;

    spin_lock_irqsave(&state->lock, flags);
    state->snapshot.active = false;
    razer_dock_pairing_retire(state);
    razer_dock_state_retire(state);
    state->pending = 0;
    spin_unlock_irqrestore(&state->lock, flags);

    mutex_lock(&state->notify_lock);
    state->control = NULL;
    state->notify = NULL;
    mutex_unlock(&state->notify_lock);
    cancel_work_sync(&state->work);
    if (control)
        put_device(&control->dev);
}

void razer_dock_state_put(struct razer_dock_state *state)
{
    bool final;

    if (!state)
        return;
    mutex_lock(&razer_dock_states_lock);
    final = kref_put(&state->ref, razer_dock_state_unlink);
    mutex_unlock(&razer_dock_states_lock);
    if (!final)
        return;

    mutex_lock(&state->lifecycle);
    if (state->source) {
        put_device(&state->source->dev);
        state->source = NULL;
    }
    razer_dock_state_unbind_locked(state);
    mutex_unlock(&state->lifecycle);
    usb_put_dev(state->usb);
    kfree(state);
}

int razer_dock_state_bind(struct razer_dock_state *state, struct hid_device *hdev, razer_dock_notify_fn notify)
{
    unsigned long flags;
    int err = 0;

    if (!hdev || !notify)
        return -EINVAL;
    if (hdev->bus != BUS_USB || !hdev->dev.parent || !hdev->dev.parent->parent || hid_to_usb_dev(hdev) != state->usb)
        return -ENODEV;
    if (razer_dock_interface_role(hdev) != RAZER_DOCK_INTERFACE_CONTROL)
        return -EOPNOTSUPP;

    mutex_lock(&state->lifecycle);
    if (state->control) {
        err = -EBUSY;
        goto out;
    }
    mutex_lock(&state->notify_lock);
    spin_lock_irqsave(&state->lock, flags);
    if (state->snapshot.token.generation >= U64_MAX - 1) {
        err = -EOVERFLOW;
    } else {
        get_device(&hdev->dev);
        state->control = hdev;
        state->notify = notify;
        razer_dock_state_retire(state);
        state->snapshot.active = true;
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
    }
    spin_unlock_irqrestore(&state->lock, flags);
    mutex_unlock(&state->notify_lock);
out:
    mutex_unlock(&state->lifecycle);
    return err;
}

int razer_dock_state_unbind(struct razer_dock_state *state, struct hid_device *hdev)
{
    int err = 0;

    mutex_lock(&state->lifecycle);
    if (!hdev || state->control != hdev)
        err = -ENOENT;
    else
        razer_dock_state_unbind_locked(state);
    mutex_unlock(&state->lifecycle);
    return err;
}

void razer_dock_state_snapshot(struct razer_dock_state *state, struct razer_dock_snapshot *snapshot)
{
    unsigned long flags;

    spin_lock_irqsave(&state->lock, flags);
    *snapshot = state->snapshot;
    spin_unlock_irqrestore(&state->lock, flags);
}

int razer_dock_state_invalidate(struct razer_dock_state *state, struct razer_dock_token token)
{
    unsigned long flags;
    int err;

    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_state_current(state, token);
    if (!err) {
        razer_dock_pairing_retire(state);
        err = razer_dock_state_retire(state);
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
    }
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

static int razer_dock_state_apply(struct razer_dock_state *state, struct razer_dock_token token, const struct razer_dock_event *event)
{
    struct razer_dock_snapshot *snapshot = &state->snapshot;
    int err = razer_dock_state_current(state, token);

    if (err)
        return err;
    if (event->type == RAZER_DOCK_EVENT_LINK) {
        if (snapshot->link != event->value.link) {
            err = razer_dock_state_retire(state);
            if (err)
                return err;
            snapshot->link = event->value.link;
            razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
            err = 1;
        }
    } else if (!snapshot->identity_valid || snapshot->link != RAZER_DOCK_LINK_UP) {
        err = -ENODATA;
    } else if (!event->value.dpi.x || !event->value.dpi.y || event->value.dpi.x > 50000 || event->value.dpi.y > 50000) {
        err = -ERANGE;
    } else if (snapshot->dpi_sequence == U64_MAX) {
        snapshot->dpi_valid = false;
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_DPI);
        err = -EOVERFLOW;
    } else {
        /* Count every valid announcement, including equal values after a host
         * setting operation. Never manufacture an announcement from a setter.
         * Keep the existing changed-value return convention for legacy callers.
         */
        err = !snapshot->dpi_valid || snapshot->dpi_x != event->value.dpi.x || snapshot->dpi_y != event->value.dpi.y;
        snapshot->dpi_x = event->value.dpi.x;
        snapshot->dpi_y = event->value.dpi.y;
        snapshot->dpi_valid = true;
        ++snapshot->dpi_sequence;
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_DPI);
    }
    return err;
}

int razer_dock_state_report(struct razer_dock_state *state, struct razer_dock_token token, const u8 *data, size_t size)
{
    struct razer_dock_event event;
    unsigned long flags;
    int err = razer_dock_decode_notification(data, size, &event);

    if (err <= 0)
        return err;
    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_state_apply(state, token, &event);
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

int razer_dock_state_source_bind(struct razer_dock_state *state, struct hid_device *hdev)
{
    unsigned long flags;
    int err = 0;

    if (razer_dock_interface_role(hdev) != RAZER_DOCK_INTERFACE_NOTIFICATION || hid_to_usb_dev(hdev) != state->usb)
        return -ENODEV;
    mutex_lock(&state->lifecycle);
    spin_lock_irqsave(&state->lock, flags);
    if (state->source) {
        err = -EBUSY;
    } else if (state->snapshot.token.generation >= U64_MAX - 1) {
        err = -EOVERFLOW;
    } else {
        get_device(&hdev->dev);
        state->source = hdev;
        razer_dock_pairing_retire(state);
        err = razer_dock_state_retire(state);
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
    }
    spin_unlock_irqrestore(&state->lock, flags);
    mutex_unlock(&state->lifecycle);
    return err;
}

int razer_dock_state_source_unbind(struct razer_dock_state *state, struct hid_device *hdev)
{
    unsigned long flags;
    int err = 0;

    mutex_lock(&state->lifecycle);
    spin_lock_irqsave(&state->lock, flags);
    if (!hdev || state->source != hdev) {
        err = -ENOENT;
    } else {
        state->source = NULL;
        razer_dock_pairing_retire(state);
        razer_dock_state_retire(state);
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
    }
    spin_unlock_irqrestore(&state->lock, flags);
    if (!err)
        put_device(&hdev->dev);
    mutex_unlock(&state->lifecycle);
    return err;
}

int razer_dock_state_source_report(struct razer_dock_state *state, struct hid_device *hdev, const u8 *data, size_t size)
{
    struct razer_dock_event event;
    unsigned long flags;
    int err;

    if (data && size >= 2 && data[0] == 5 && data[1] == 0x37)
        return razer_dock_state_pairing_source_report(state, hdev, data, size);
    err = razer_dock_decode_notification(data, size, &event);

    if (err <= 0)
        return err;
    spin_lock_irqsave(&state->lock, flags);
    if (!hdev || state->source != hdev)
        err = -ENODEV;
    else
        err = razer_dock_state_apply(state, state->snapshot.token, &event);
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

int razer_dock_state_confirm(struct razer_dock_state *state, struct razer_dock_token token, const struct razer_report *before, const struct razer_report *serial, const struct razer_report *after, struct razer_dock_snapshot *confirmed)
{
    struct razer_dock_slots first, last;
    struct razer_dock_snapshot *snapshot = &state->snapshot;
    char decoded[RAZER_DOCK_SERIAL_MAX + 1] = {0};
    unsigned long flags;
    int err;

    if (!confirmed)
        return -EINVAL;
    err = razer_dock_decode_slots(before, &first);
    if (!err)
        err = razer_dock_decode_slots(after, &last);
    if (!err)
        err = razer_dock_decode_serial(serial, decoded, sizeof(decoded));
    if (err) {
        /* A failed current confirmation makes the old observation unknown.
         * Stale malformed results must not retire a replacement generation.
         */
        razer_dock_state_invalidate(state, token);
        return err;
    }

    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_state_current(state, token);
    if (err)
        goto out;
    if (!first.count || !last.count || !first.slots[0].available || !last.slots[0].available) {
        err = -ENODEV;
    } else if (first.slots[0].pid != last.slots[0].pid) {
        err = -ESTALE;
    } else if (first.slots[0].pid != 0x00e8) {
        err = -EOPNOTSUPP;
    }
    if (err) {
        razer_dock_state_retire(state);
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
        goto out;
    }
    if (snapshot->link == RAZER_DOCK_LINK_DOWN) {
        err = -ENODEV;
        goto out;
    }
    if (!snapshot->identity_valid || strcmp(snapshot->serial, decoded)) {
        err = razer_dock_state_retire(state);
        if (err)
            goto out;
        snapshot->link = RAZER_DOCK_LINK_UP;
        snapshot->identity_valid = true;
        snapshot->pid = 0x00e8;
        memcpy(snapshot->serial, decoded, sizeof(decoded));
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
    }
    *confirmed = *snapshot;
out:
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

int razer_dock_state_check(struct razer_dock_state *state, struct razer_dock_token token)
{
    unsigned long flags;
    int err;

    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_state_current(state, token);
    if (!err && (!state->snapshot.identity_valid || state->snapshot.link != RAZER_DOCK_LINK_UP))
        err = -ENODATA;
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

int razer_dock_state_route_check(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token token)
{
    unsigned long flags;
    int err;

    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_state_current(state, token);
    if (!err && state->control != hdev)
        err = -ENODEV;
    if (!err && !state->source)
        err = -EAGAIN;
    if (!err && state->snapshot.link == RAZER_DOCK_LINK_DOWN)
        err = -ENODEV;
    if (!err && state->pairing.phase != RAZER_DOCK_PAIR_IDLE && state->pairing.phase != RAZER_DOCK_PAIR_VERIFIED &&
        state->pairing.phase != RAZER_DOCK_PAIR_VERIFYING)
        err = -EBUSY;
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

static int razer_dock_pairing_current(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token token)
{
    if (!state->snapshot.active || state->control != hdev || !hdev)
        return -ENODEV;
    if (!state->source)
        return -EAGAIN;
    if (state->pairing.token.generation == U64_MAX)
        return -EOVERFLOW;
    if (token.instance != state->pairing.token.instance || token.generation != state->pairing.token.generation)
        return -ESTALE;
    return 0;
}

static int razer_dock_pairing_report_locked(struct razer_dock_state *state, struct hid_device *hdev, const struct razer_dock_nearby *nearby)
{
    int err = 1;

    if (!hdev || state->source != hdev || !state->snapshot.active)
        err = -ENODEV;
    else if (state->pairing.phase != RAZER_DOCK_PAIR_SCANNING)
        err = 0;
    else if (!nearby->complete) {
        state->pairing.announcement_started = true;
        state->pairing.nearby = *nearby;
    } else if (state->pairing.announcement_started) {
        state->pairing.nearby = *nearby;
        state->pairing.phase = RAZER_DOCK_PAIR_RESULTS;
    } else {
        err = -EAGAIN;
    }
    return err;
}

int razer_dock_state_pairing_report(struct razer_dock_state *state, struct hid_device *hdev, const struct razer_dock_nearby *nearby)
{
    unsigned long flags;
    size_t i;
    int err;

    if (!nearby || nearby->count > RAZER_DOCK_NEARBY_MAX || (!nearby->complete && nearby->count))
        return -EINVAL;
    for (i = 0; i < RAZER_DOCK_NEARBY_MAX; ++i)
        if (i < nearby->count ? !nearby->pids[i] || nearby->pids[i] == 0xffff : nearby->pids[i] != 0)
            return -EINVAL;
    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_pairing_report_locked(state, hdev, nearby);
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

int razer_dock_state_pairing_source_report(struct razer_dock_state *state, struct hid_device *hdev, const u8 *data, size_t size)
{
    struct razer_dock_nearby nearby;
    struct razer_dock_token token;
    unsigned long flags;
    int err;

    spin_lock_irqsave(&state->lock, flags);
    token = state->pairing.token;
    err = !hdev || state->source != hdev || !state->snapshot.active ? -ENODEV : 0;
    spin_unlock_irqrestore(&state->lock, flags);
    if (err)
        return err;
    err = razer_dock_decode_nearby(data, size, &nearby);
    if (err <= 0)
        return err;
    spin_lock_irqsave(&state->lock, flags);
    if (token.instance != state->pairing.token.instance || token.generation != state->pairing.token.generation)
        err = -ESTALE;
    else
        err = razer_dock_pairing_report_locked(state, hdev, &nearby);
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

static void razer_dock_pairing_snapshot_locked(struct razer_dock_state *state, u64 now_ms, struct razer_dock_pairing_snapshot *snapshot)
{
    *snapshot = state->pairing;
    if (!state->snapshot.active || !state->source ||
        (snapshot->phase != RAZER_DOCK_PAIR_IDLE && snapshot->phase != RAZER_DOCK_PAIR_VERIFIED && now_ms >= snapshot->deadline_ms) ||
        (snapshot->phase == RAZER_DOCK_PAIR_VERIFIED && (!state->snapshot.identity_valid || state->snapshot.link != RAZER_DOCK_LINK_UP)))
        snapshot->phase = RAZER_DOCK_PAIR_UNCERTAIN;
}

void razer_dock_state_pairing_snapshot(struct razer_dock_state *state, u64 now_ms, struct razer_dock_pairing_snapshot *snapshot)
{
    unsigned long flags;

    spin_lock_irqsave(&state->lock, flags);
    razer_dock_pairing_snapshot_locked(state, now_ms, snapshot);
    spin_unlock_irqrestore(&state->lock, flags);
}

void razer_dock_state_pairing_status(struct razer_dock_state *state, u64 now_ms, struct razer_dock_pairing_snapshot *pairing, struct razer_dock_snapshot *identity)
{
    unsigned long flags;

    spin_lock_irqsave(&state->lock, flags);
    razer_dock_pairing_snapshot_locked(state, now_ms, pairing);
    *identity = state->snapshot;
    spin_unlock_irqrestore(&state->lock, flags);
}

int razer_dock_state_pairing_check(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token token, u64 now_ms)
{
    unsigned long flags;
    int err;

    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_pairing_current(state, hdev, token);
    if (!err && state->pairing.phase != RAZER_DOCK_PAIR_IDLE && state->pairing.phase != RAZER_DOCK_PAIR_VERIFIED && now_ms >= state->pairing.deadline_ms)
        err = -ETIME;
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

int razer_dock_state_pairing_begin(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token expected, u64 now_ms, struct razer_dock_token *token)
{
    unsigned long flags;
    int err;

    if (!token || now_ms > U64_MAX - 30000)
        return -EINVAL;
    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_pairing_current(state, hdev, expected);
    if (!err && state->pairing.phase != RAZER_DOCK_PAIR_IDLE)
        err = -EBUSY;
    if (!err && state->pairing.token.generation >= U64_MAX - 1)
        err = -EOVERFLOW;
    if (!err) {
        ++state->pairing.token.generation;
        state->pairing.phase = RAZER_DOCK_PAIR_SCANNING;
        state->pairing.deadline_ms = now_ms + 30000;
        state->pairing.announcement_started = false;
        memset(&state->pairing.nearby, 0, sizeof(state->pairing.nearby));
        err = razer_dock_state_retire(state);
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
        *token = state->pairing.token;
    }
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

int razer_dock_state_pairing_phase(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token token, u64 now_ms, enum razer_dock_pairing_phase phase)
{
    struct razer_dock_pairing_snapshot *pairing = &state->pairing;
    unsigned long flags;
    int err;

    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_pairing_current(state, hdev, token);
    if (err)
        goto out;
    if (phase == RAZER_DOCK_PAIR_SELECTING) {
        if (pairing->phase != RAZER_DOCK_PAIR_RESULTS || !pairing->nearby.complete ||
            pairing->nearby.count != 1 || pairing->nearby.pids[0] != 0x00e8)
            err = -EINVAL;
        else if (now_ms >= pairing->deadline_ms)
            err = -ETIME;
    } else if (phase == RAZER_DOCK_PAIR_VERIFYING) {
        if ((pairing->phase == RAZER_DOCK_PAIR_SCANNING || pairing->phase == RAZER_DOCK_PAIR_VERIFYING) && now_ms < pairing->deadline_ms)
            err = -EBUSY;
        else if (pairing->phase == RAZER_DOCK_PAIR_SELECTING && now_ms >= pairing->deadline_ms)
            err = -ETIME;
        else if (now_ms > U64_MAX - 30000)
            err = -EOVERFLOW;
        else if (pairing->phase != RAZER_DOCK_PAIR_SELECTING)
            pairing->deadline_ms = now_ms + 30000;
    } else if (phase == RAZER_DOCK_PAIR_VERIFIED) {
        if (now_ms >= pairing->deadline_ms)
            err = -ETIME;
        else if (pairing->phase != RAZER_DOCK_PAIR_VERIFYING || !state->snapshot.identity_valid ||
                 state->snapshot.pid != 0x00e8 || state->snapshot.link != RAZER_DOCK_LINK_UP)
            err = -ENODATA;
    } else if (phase != RAZER_DOCK_PAIR_UNCERTAIN) {
        err = -EINVAL;
    }
    if (!err && phase == RAZER_DOCK_PAIR_UNCERTAIN) {
        err = razer_dock_state_retire(state);
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
    }
    if (!err)
        pairing->phase = phase;
out:
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}

int razer_dock_state_pairing_reconciled(struct razer_dock_state *state, struct hid_device *hdev, struct razer_dock_token token, bool empty)
{
    unsigned long flags;
    int err;

    spin_lock_irqsave(&state->lock, flags);
    err = razer_dock_pairing_current(state, hdev, token);
    if (!err && state->pairing.phase != RAZER_DOCK_PAIR_VERIFYING)
        err = -EINVAL;
    if (!err && empty && state->pairing.token.generation >= U64_MAX - 1)
        err = -EOVERFLOW;
    if (!err && empty) {
        razer_dock_pairing_retire(state);
        state->pairing.phase = RAZER_DOCK_PAIR_IDLE;
        err = razer_dock_state_retire(state);
        razer_dock_state_changed(state, RAZER_DOCK_CHANGE_ALL);
    }
    spin_unlock_irqrestore(&state->lock, flags);
    return err;
}
