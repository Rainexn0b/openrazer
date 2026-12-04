// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Mouse Dock Pro wire values adapted from the Dennis/karaktaka and Joseph
 * Dalrymple/Swivelgames implementation at 8b1b4099c5c2e5b1264001daa56f50c90c1bb154.
 * Strict framing/error handling and non-publishing helpers are local adaptations.
 */

#include <linux/kernel.h>
#include <linux/errno.h>
#include <linux/hid.h>
#include <linux/mutex.h>
#include <linux/string.h>
#include <linux/usb/input.h>

#include "razercommon.h"
#include "razerchromacommon.h"
#include "razeraccessory_driver.h"
#include "razeraccessory_dock.h"

struct razer_dock_poll_encoding {
    u16 rate;
    u8 hyper;
    u8 plain;
};

static const struct razer_dock_poll_encoding razer_dock_poll_encodings[] = {
    {125, 0x40, 0x08},
    {500, 0x10, 0x02},
    {1000, 0x08, 0x01},
    {2000, 0x04, 0},
    {4000, 0x02, 0},
    {8000, 0x01, 0},
};

static int razer_dock_payload_size(const struct razer_report *report, size_t minimum)
{
    if (!report || minimum > sizeof(report->arguments))
        return -EINVAL;
    if (report->data_size < minimum || report->data_size > sizeof(report->arguments))
        return -EMSGSIZE;
    return 0;
}

static int razer_dock_validate_request(const struct razer_report *request)
{
    /* This core handles single-packet commands only. Never send a stale reply
     * as a request or silently accept an unsupported framing/protocol variant.
     */
    if (!request || request->data_size > sizeof(request->arguments) ||
        request->status || request->protocol_type || request->remaining_packets || request->reserved)
        return -EINVAL;
    return 0;
}

int razer_dock_validate_reply(const struct razer_report *request, const struct razer_report *response, size_t minimum)
{
    struct razer_report checksum;
    int err;

    if (razer_dock_validate_request(request) || !response || minimum > sizeof(response->arguments) ||
        (request->transaction_id.id != RAZER_DOCK_MOUSE_TRANSACTION &&
         request->transaction_id.id != RAZER_DOCK_STATUS_TRANSACTION &&
         !(request->transaction_id.id == 0xff && request->command_class == 0 &&
           request->command_id.id == 0x86 && request->data_size == 3)))
        return -EINVAL;
    err = razer_dock_payload_size(response, 0);
    if (err)
        return err;
    if (!razer_report_matches(request, response) ||
        response->transaction_id.id != request->transaction_id.id ||
        response->protocol_type != request->protocol_type || response->reserved)
        return -EPROTO;

    checksum = *response;
    if (response->crc != razer_calculate_crc(&checksum))
        return -EBADMSG;

    switch (response->status) {
    case RAZER_CMD_SUCCESSFUL:
        return razer_dock_payload_size(response, minimum);
    case RAZER_CMD_BUSY:
        return -EBUSY;
    case RAZER_CMD_NOT_SUPPORTED:
        return -EOPNOTSUPP;
    case RAZER_CMD_TIMEOUT:
        return -ETIMEDOUT;
    default:
        return -EIO;
    }
}

/* The caller holds the physical dock's command lock for the whole operation.
 * Keep explicit device rejection distinct from an identical USB errno: only
 * a validated unsupported reply authorizes trying another command family.
 */
static int razer_dock_exchange_result_locked(struct hid_device *hdev, enum razer_dock_channel channel, const struct razer_report *request, struct razer_report *response, size_t minimum, bool *unsupported, bool *busy, const struct razer_dock_guard *guard)
{
    struct usb_device *usb;
    struct usb_interface *intf;
    struct razer_report wire, reply = {0};
    int err;

    if (unsupported)
        *unsupported = false;
    if (busy)
        *busy = false;
    if (!response || response == request)
        return -EINVAL;
    memset(response, 0, sizeof(*response));
    if (!hdev || razer_dock_validate_request(request) || minimum > sizeof(reply.arguments) ||
        (channel != RAZER_DOCK_MOUSE && channel != RAZER_DOCK_STATUS && channel != RAZER_DOCK_PAIRING_STATUS))
        return -EINVAL;
    if (channel == RAZER_DOCK_PAIRING_STATUS &&
        (request->command_class != 0 || request->command_id.id != 0x86 || request->data_size != 3))
        return -EINVAL;
    if (hdev->bus != BUS_USB || !hdev->dev.parent || !hdev->dev.parent->parent)
        return -ENODEV;
    usb = hid_to_usb_dev(hdev);
    intf = to_usb_interface(hdev->dev.parent);
    if (le16_to_cpu(usb->descriptor.idVendor) != USB_VENDOR_ID_RAZER ||
        le16_to_cpu(usb->descriptor.idProduct) != USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO)
        return -ENODEV;
    if (intf->cur_altsetting->desc.bInterfaceNumber != 0 ||
        intf->cur_altsetting->desc.bInterfaceProtocol != USB_INTERFACE_PROTOCOL_MOUSE)
        return -EOPNOTSUPP;

    wire = *request;
    wire.transaction_id.id = channel == RAZER_DOCK_MOUSE ? RAZER_DOCK_MOUSE_TRANSACTION : RAZER_DOCK_STATUS_TRANSACTION;
    if (channel == RAZER_DOCK_PAIRING_STATUS)
        wire.transaction_id.id = 0xff;
    wire.crc = razer_calculate_crc(&wire);

    if (guard) {
        if (!guard->check)
            return -EINVAL;
        err = guard->check(guard->context);
        if (err)
            return err;
    }

    /* One exchange, never a hidden RF retry. */
    err = razer_get_usb_response(hdev, 0, &wire, 0, &reply, RAZER_DOCK_MOUSE_WAIT_US);
    if (err > 0)
        err = -EMSGSIZE;
    if (!err) {
        err = razer_dock_validate_reply(&wire, &reply, minimum);
        if (unsupported && err == -EOPNOTSUPP)
            *unsupported = true;
        if (busy && err == -EBUSY)
            *busy = true;
    }
    if (guard) {
        int stale = guard->check(guard->context);

        if (stale) {
            if (unsupported)
                *unsupported = false;
            if (busy)
                *busy = false;
            return stale;
        }
    }
    if (!err)
        *response = reply;
    return err;
}

int razer_dock_exchange_locked(struct hid_device *hdev, enum razer_dock_channel channel, const struct razer_report *request, struct razer_report *response, size_t minimum, bool *unsupported, const struct razer_dock_guard *guard)
{
    return razer_dock_exchange_result_locked(hdev, channel, request, response, minimum, unsupported, NULL, guard);
}

int razer_dock_pairing_status_locked(struct hid_device *hdev, const struct razer_dock_guard *guard, bool *complete)
{
    struct razer_report request = get_razer_report(0, 0x86, 3), response;
    bool busy;
    int err;

    if (!guard || !guard->check || !complete)
        return -EINVAL;
    err = razer_dock_exchange_result_locked(hdev, RAZER_DOCK_PAIRING_STATUS, &request, &response, 3, NULL, &busy, guard);
    if (err && !busy)
        return err;
    *complete = !busy;
    return 0;
}

int razer_dock_exchange(struct hid_device *hdev, struct mutex *lock, enum razer_dock_channel channel, const struct razer_report *request, struct razer_report *response, size_t minimum)
{
    int err;

    if (!lock)
        return -EINVAL;
    mutex_lock(lock);
    err = razer_dock_exchange_locked(hdev, channel, request, response, minimum, NULL, NULL);
    mutex_unlock(lock);
    return err;
}

int razer_dock_decode_slots(const struct razer_report *response, struct razer_dock_slots *slots)
{
    struct razer_dock_slots decoded = {0};
    size_t i, offset;
    int err;

    if (!slots)
        return -EINVAL;
    err = razer_dock_payload_size(response, 1);
    if (err)
        return err;
    decoded.count = response->arguments[0];
    if (decoded.count > ARRAY_SIZE(decoded.slots) || response->data_size < 1 + 3 * decoded.count)
        return -EMSGSIZE;
    for (i = 0; i < decoded.count; ++i) {
        offset = 1 + 3 * i;
        if (response->arguments[offset] > 1)
            return -EPROTO;
        decoded.slots[i].available = response->arguments[offset] == 1;
        decoded.slots[i].pid = ((u16)response->arguments[offset + 1] << 8) | response->arguments[offset + 2];
        if (decoded.slots[i].available && (!decoded.slots[i].pid || decoded.slots[i].pid == 0xffff))
            return -EPROTO;
    }
    *slots = decoded;
    return 0;
}

int razer_dock_decode_serial(const struct razer_report *response, char *serial, size_t capacity)
{
    char decoded[RAZER_DOCK_SERIAL_MAX + 1] = {0};
    size_t i;
    int err;

    if (!serial)
        return -EINVAL;
    err = razer_dock_payload_size(response, 1);
    if (err)
        return err;
    for (i = 0; i < response->data_size && response->arguments[i]; ++i) {
        u8 byte = response->arguments[i];

        if (i == RAZER_DOCK_SERIAL_MAX)
            return -EMSGSIZE;
        if (!((byte >= 'A' && byte <= 'Z') || (byte >= '0' && byte <= '9')))
            return -EPROTO;
        decoded[i] = byte;
    }
    if (!i)
        return -ENODATA;
    if (capacity < i + 1)
        return -ENOSPC;
    memcpy(serial, decoded, i + 1);
    return 0;
}

int razer_dock_decode_poll_rate(const struct razer_report *response, enum razer_dock_poll_family family, u16 *rate)
{
    size_t i;
    u8 code;
    int err;

    if (!rate || (family != RAZER_DOCK_POLL_HYPER && family != RAZER_DOCK_POLL_PLAIN))
        return -EINVAL;
    err = razer_dock_payload_size(response, family == RAZER_DOCK_POLL_HYPER ? 2 : 1);
    if (err)
        return err;
    code = response->arguments[family == RAZER_DOCK_POLL_HYPER ? 1 : 0];
    for (i = 0; i < ARRAY_SIZE(razer_dock_poll_encodings); ++i) {
        u8 candidate = family == RAZER_DOCK_POLL_HYPER ? razer_dock_poll_encodings[i].hyper : razer_dock_poll_encodings[i].plain;

        if (candidate && code == candidate) {
            *rate = razer_dock_poll_encodings[i].rate;
            return 0;
        }
    }
    return -ERANGE;
}

int razer_dock_decode_notification(const u8 *data, size_t size, struct razer_dock_event *event)
{
    struct razer_dock_event decoded = {0};

    if (!event || (!data && size))
        return -EINVAL;
    if (!size || data[0] != 0x05)
        return 0;
    if (size < 2)
        return -EMSGSIZE;
    if (data[1] != 0x09 && data[1] != 0x02)
        return 0;
    if (size > RAZER_DOCK_NOTIFICATION_MAX || size < (data[1] == 0x09 ? 3 : 6))
        return -EMSGSIZE;
    if (data[1] == 0x09) {
        decoded.type = RAZER_DOCK_EVENT_LINK;
        if (data[2] == 0x02)
            decoded.value.link = RAZER_DOCK_LINK_DOWN;
        else if (data[2] == 0x03)
            decoded.value.link = RAZER_DOCK_LINK_UP;
        else
            return -EPROTO;
    } else {
        decoded.type = RAZER_DOCK_EVENT_DPI;
        decoded.value.dpi.x = ((u16)data[2] << 8) | data[3];
        decoded.value.dpi.y = ((u16)data[4] << 8) | data[5];
    }
    *event = decoded;
    return 1;
}

/* PID-only discovery evidence, independently decoded from link/DPI input. */
int razer_dock_decode_nearby(const u8 *data, size_t size, struct razer_dock_nearby *nearby)
{
    struct razer_dock_nearby decoded = {0};
    size_t i;

    if (!nearby || (!data && size))
        return -EINVAL;
    if (!size || data[0] != 5)
        return 0;
    if (size < 2)
        return -EMSGSIZE;
    if (data[1] != 0x37)
        return 0;
    if (size != 16)
        return -EMSGSIZE;
    if ((data[2] != 1 && data[2] != 2) || data[3] > RAZER_DOCK_NEARBY_MAX || (data[2] == 1 && data[3]))
        return -EPROTO;
    decoded.complete = data[2] == 2;
    decoded.count = data[3];
    for (i = 0; i < RAZER_DOCK_NEARBY_MAX; ++i) {
        u16 pid = ((u16)data[4 + 2 * i] << 8) | data[5 + 2 * i];

        if (i < decoded.count) {
            if (!pid || pid == 0xffff)
                return -EPROTO;
            decoded.pids[i] = pid;
        } else if (pid) {
            return -EPROTO;
        }
    }
    *nearby = decoded;
    return 1;
}

int razer_dock_query_slots(struct hid_device *hdev, struct mutex *lock, struct razer_dock_slots *slots)
{
    struct razer_report request = get_razer_report(0x00, 0xbf, 0x1f), response;
    int err;

    if (!slots)
        return -EINVAL;
    err = razer_dock_exchange(hdev, lock, RAZER_DOCK_STATUS, &request, &response, 1);
    return err ? err : razer_dock_decode_slots(&response, slots);
}

int razer_dock_get_mouse_serial(struct hid_device *hdev, struct mutex *lock, char *serial, size_t capacity)
{
    struct razer_report request = razer_chroma_standard_get_serial(), response;
    int err;

    if (!serial || !capacity)
        return -EINVAL;
    err = razer_dock_exchange(hdev, lock, RAZER_DOCK_MOUSE, &request, &response, RAZER_DOCK_SERIAL_MAX);
    return err ? err : razer_dock_decode_serial(&response, serial, capacity);
}

static int razer_dock_get_poll_family_locked(struct hid_device *hdev, enum razer_dock_poll_family family, u16 *rate, bool *unsupported, const struct razer_dock_guard *guard)
{
    struct razer_report request, response;
    int err;

    request = family == RAZER_DOCK_POLL_HYPER ? razer_chroma_misc_get_polling_rate2() : razer_chroma_misc_get_polling_rate();
    err = razer_dock_exchange_locked(hdev, RAZER_DOCK_MOUSE, &request, &response, family == RAZER_DOCK_POLL_HYPER ? 2 : 1, unsupported, guard);
    return err ? err : razer_dock_decode_poll_rate(&response, family, rate);
}

int razer_dock_get_poll_rate_locked(struct hid_device *hdev, u16 *rate, const struct razer_dock_guard *guard)
{
    bool unsupported;
    int err;

    if (!rate)
        return -EINVAL;
    err = razer_dock_get_poll_family_locked(hdev, RAZER_DOCK_POLL_HYPER, rate, &unsupported, guard);
    if (unsupported)
        err = razer_dock_get_poll_family_locked(hdev, RAZER_DOCK_POLL_PLAIN, rate, NULL, guard);
    return err;
}

int razer_dock_get_poll_rate(struct hid_device *hdev, struct mutex *lock, u16 *rate)
{
    int err;

    if (!rate || !lock)
        return -EINVAL;
    mutex_lock(lock);
    err = razer_dock_get_poll_rate_locked(hdev, rate, NULL);
    mutex_unlock(lock);
    return err;
}

static int razer_dock_build_poll_write(u16 rate, enum razer_dock_poll_family family, struct razer_report *request)
{
    size_t i;

    for (i = 0; i < ARRAY_SIZE(razer_dock_poll_encodings); ++i) {
        if (razer_dock_poll_encodings[i].rate != rate)
            continue;
        if (family == RAZER_DOCK_POLL_HYPER)
            *request = razer_chroma_misc_set_polling_rate2(rate, 0x01); /* Live slot, not stored/default slot 0. */
        else if (razer_dock_poll_encodings[i].plain)
            *request = razer_chroma_misc_set_polling_rate(rate);
        else
            return -EOPNOTSUPP;
        return 0;
    }
    return -EINVAL;
}

bool razer_dock_poll_rate_supported(u16 rate)
{
    size_t i;

    for (i = 0; i < ARRAY_SIZE(razer_dock_poll_encodings); ++i)
        if (razer_dock_poll_encodings[i].rate == rate)
            return true;
    return false;
}

int razer_dock_set_poll_rate_locked(struct hid_device *hdev, u16 rate, const struct razer_dock_guard *guard)
{
    enum razer_dock_poll_family family = RAZER_DOCK_POLL_HYPER;
    struct razer_report request, response;
    bool unsupported;
    u16 observed;
    int err;

    err = razer_dock_build_poll_write(rate, family, &request);
    if (err)
        return err;
    err = razer_dock_exchange_locked(hdev, RAZER_DOCK_MOUSE, &request, &response, 0, &unsupported, guard);
    if (unsupported) {
        family = RAZER_DOCK_POLL_PLAIN;
        err = razer_dock_build_poll_write(rate, family, &request);
        if (!err)
            err = razer_dock_exchange_locked(hdev, RAZER_DOCK_MOUSE, &request, &response, 0, NULL, guard);
    }
    if (err)
        return err;

    /* A successful write ACK is not an applied observation. Verify using the
     * same family; do not retry a write or silently reinterpret another family.
     */
    err = razer_dock_get_poll_family_locked(hdev, family, &observed, NULL, guard);
    if (!err && observed != rate)
        err = -EIO;
    return err;
}

int razer_dock_set_poll_rate(struct hid_device *hdev, struct mutex *lock, u16 rate)
{
    struct razer_report request;
    int err;

    if (!lock)
        return -EINVAL;
    /* Preserve validation before lock acquisition in the existing wrapper. */
    err = razer_dock_build_poll_write(rate, RAZER_DOCK_POLL_HYPER, &request);
    if (err)
        return err;
    mutex_lock(lock);
    err = razer_dock_set_poll_rate_locked(hdev, rate, NULL);
    mutex_unlock(lock);
    return err;
}
