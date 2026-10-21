# SPDX-License-Identifier: GPL-2.0-or-later

"""Compile the real dock protocol core and USB helpers with fake USB, never HID I/O."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/types.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint16_t __be16;
typedef unsigned int uint;
typedef unsigned long ulong;
#undef static_assert
#define static_assert(condition) _Static_assert(condition, #condition)
#define ARRAY_SIZE(value) (sizeof(value) / sizeof((value)[0]))
#define WARN_ON(value) (!!(value))
#define WARN_ONCE(value, ...) (!!(value))
#define hid_warn(...) ((void)0)
#define le16_to_cpu(value) (value)
#define USB_INTERFACE_PROTOCOL_MOUSE 2
#define BUS_USB 3
#define HID_REQ_SET_REPORT 9
#define HID_REQ_GET_REPORT 1
#define USB_TYPE_CLASS 0x20
#define USB_RECIP_INTERFACE 1
#define USB_DIR_OUT 0
#define USB_DIR_IN 0x80
#define USB_CTRL_SET_TIMEOUT 5000
#define GFP_KERNEL 0
#define hid_to_usb_dev(hid) ((struct usb_device *)((hid)->dev.parent->parent))
#define to_usb_interface(dev) ((struct usb_interface *)(dev))

struct device { struct device *parent; };
struct usb_device { struct device dev; struct { u16 idVendor, idProduct; } descriptor; };
struct usb_host_interface { struct { u8 bInterfaceProtocol, bInterfaceNumber; } desc; };
struct usb_interface { struct device dev; struct usb_host_interface *cur_altsetting; };
struct hid_device { struct device dev; unsigned int bus; };
struct mutex { pthread_mutex_t native; int locks, unlocks; };
static struct mutex command_lock = { .native = PTHREAD_MUTEX_INITIALIZER };
static _Thread_local bool held;
static _Thread_local bool contender;
static pthread_mutex_t barrier = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed = PTHREAD_COND_INITIALIZER;
static bool pause_ack, ack_paused, release_ack, contender_waiting;
static int cases;

static void mutex_lock(struct mutex *lock)
{
    assert(lock == &command_lock && !held);
    if (contender) {
        pthread_mutex_lock(&barrier);
        contender_waiting = true;
        pthread_cond_broadcast(&changed);
        pthread_mutex_unlock(&barrier);
    }
    assert(pthread_mutex_lock(&lock->native) == 0);
    held = true;
    ++lock->locks;
}

static void mutex_unlock(struct mutex *lock)
{
    assert(lock == &command_lock && held);
    held = false;
    ++lock->unlocks;
    assert(pthread_mutex_unlock(&lock->native) == 0);
}
"""

FAKES = r"""
struct step {
    u8 transaction, command, size, args[80];
    struct razer_report response;
    int send_error, recv_error;
};
static struct usb_device dock = { .descriptor = {0x1532, 0x00a4} };
static struct usb_host_interface alt = { .desc = {2, 0} };
static struct usb_interface intf = { .dev = { .parent = &dock.dev }, .cur_altsetting = &alt };
static struct hid_device hid = { .dev = { .parent = &intf.dev }, .bus = BUS_USB };
static struct step steps[8];
static size_t queued, cursor;
static int sends, receives, waits;

static u8 checksum(const struct razer_report *report)
{
    const u8 *bytes = (const u8 *)report;
    u8 sum = 0;
    for (size_t i = 2; i < 88; ++i) sum ^= bytes[i];
    return sum;
}

static void fsleep(ulong wait)
{
    assert(held && wait == 31000);
    ++waits;
}

static int usb_control_msg_send(struct usb_device *usb, int endpoint, int request, int type, int value,
                                u16 index, const void *data, u16 size, int timeout, int flags)
{
    assert(held && usb == &dock && endpoint == 0 && request == 9 && type == 0x21);
    assert(value == 0x300 && index == 0 && size == 90 && timeout == 5000 && flags == 0);
    assert(cursor < queued);
    const struct razer_report *wire = data;
    struct step *next = &steps[cursor];
    assert(wire->status == 0 && wire->remaining_packets == 0 && wire->protocol_type == 0 && wire->reserved == 0);
    assert(wire->transaction_id.id == next->transaction && wire->command_class == 0);
    assert(wire->command_id.id == next->command && wire->data_size == next->size);
    assert(memcmp(wire->arguments, next->args, 80) == 0);
    assert(wire->crc == checksum(wire));
    ++sends;
    if (next->send_error) { ++cursor; return next->send_error; }
    return 0;
}

static int usb_control_msg_recv(struct usb_device *usb, int endpoint, int request, int type, int value,
                                u16 index, void *data, u16 size, int timeout, int flags)
{
    assert(held && usb == &dock && endpoint == 0 && request == 1 && type == 0xa1);
    assert(value == 0x300 && index == 0 && size == 90 && timeout == 5000 && flags == 0);
    assert(cursor < queued);
    struct step *next = &steps[cursor++];
    ++receives;
    memcpy(data, &next->response, sizeof(next->response));
    if (pause_ack && cursor == 1) {
        pthread_mutex_lock(&barrier);
        ack_paused = true;
        pthread_cond_broadcast(&changed);
        while (!release_ack) pthread_cond_wait(&changed, &barrier);
        pthread_mutex_unlock(&barrier);
    }
    return next->recv_error;
}
"""

HARNESS = r"""
static bool all_bytes(const void *data, size_t size, u8 byte)
{
    const u8 *bytes = data;
    for (size_t i = 0; i < size; ++i) if (bytes[i] != byte) return false;
    return true;
}

static struct razer_report reply(u8 transaction, u8 command, u8 size, u8 status)
{
    struct razer_report response = {0};
    response.transaction_id.id = transaction;
    response.command_id.id = command;
    response.data_size = size;
    response.status = status;
    response.crc = checksum(&response);
    return response;
}

static void reset(void)
{
    assert(cursor == queued && !held && command_lock.locks == command_lock.unlocks);
    memset(steps, 0, sizeof(steps));
    queued = cursor = sends = receives = waits = 0;
    command_lock.locks = command_lock.unlocks = 0;
}

static struct step *enqueue(u8 transaction, u8 command, u8 size, u8 response_size, u8 status)
{
    assert(queued < ARRAY_SIZE(steps));
    struct step *step = &steps[queued++];
    step->transaction = transaction;
    step->command = command;
    step->size = size;
    step->response = reply(transaction, command, response_size, status);
    return step;
}

static void finish_io(int expected_sends)
{
    assert(sends == expected_sends && waits == sends && cursor == queued && !held);
    assert(command_lock.locks == command_lock.unlocks);
    ++cases;
    reset();
}

static void test_reply_validation(void)
{
    struct razer_report request = get_razer_report(0, 0xc0, 1);
    request.transaction_id.id = 0x1f;
    struct razer_report response = reply(0x1f, 0xc0, 2, 2);
    assert(razer_dock_validate_reply(&request, &response, 2) == 0);
    const int expected[] = {-EIO, -EBUSY, 0, -EIO, -ETIMEDOUT, -EOPNOTSUPP};
    for (int status = 0; status < 256; ++status) {
        response.status = status;
        response.crc = checksum(&response);
        assert(razer_dock_validate_reply(&request, &response, 2) == (status < 6 ? expected[status] : -EIO));
        ++cases;
    }
    response = reply(0x1f, 0xc0, 2, 2);
    for (size_t offset = 1; offset < sizeof(response); ++offset) {
        for (int bit = 0; bit < 8; ++bit) {
            struct razer_report corrupt = response;
            ((u8 *)&corrupt)[offset] ^= 1 << bit;
            /* Every uncorrected framing/payload/checksum corruption must fail. */
            assert(razer_dock_validate_reply(&request, &corrupt, 2) < 0);
            ++cases;
        }
    }
    for (size_t offset = 1; offset <= 7; ++offset) {
        struct razer_report mismatch = response;
        ((u8 *)&mismatch)[offset] ^= 0x01;
        mismatch.crc = checksum(&mismatch);
        if (offset != 5) assert(razer_dock_validate_reply(&request, &mismatch, 2) == -EPROTO);
    }
    for (int size = 0; size < 256; ++size) {
        response.data_size = size;
        response.crc = checksum(&response);
        assert(razer_dock_validate_reply(&request, &response, 2) == (size >= 2 && size <= 80 ? 0 : -EMSGSIZE));
        ++cases;
    }
    response = reply(0x1f, 0xc0, 0, 5);
    assert(razer_dock_validate_reply(&request, &response, 2) == -EOPNOTSUPP); /* Error replies need no success payload. */
    assert(razer_dock_validate_reply(NULL, &response, 0) == -EINVAL);
    assert(razer_dock_validate_reply(&request, NULL, 0) == -EINVAL);
    assert(razer_dock_validate_reply(&request, &response, 81) == -EINVAL);
    request.transaction_id.id = 0x3f;
    response = reply(0x3f, 0xc0, 2, 2);
    assert(razer_dock_validate_reply(&request, &response, 2) == 0);
    request.transaction_id.id = 0xff;
    assert(razer_dock_validate_reply(&request, &response, 2) == -EINVAL);
    request.transaction_id.id = 0x3f;
    request.reserved = 1;
    assert(razer_dock_validate_reply(&request, &response, 2) == -EINVAL);
    request.reserved = 0; request.status = 2;
    assert(razer_dock_validate_reply(&request, &response, 2) == -EINVAL);
    request.status = 0; request.remaining_packets = 1;
    assert(razer_dock_validate_reply(&request, &response, 2) == -EINVAL);
    ++cases;
}

static void test_exchange(void)
{
    struct razer_report request = get_razer_report(0, 0xc0, 1), output;
    request.transaction_id.id = 0xa5; /* Never mutate the caller's template. */
    request.crc = 0xa5;
    struct razer_report original = request;
    for (int channel = 0; channel < 2; ++channel) {
        enqueue(channel ? 0x3f : 0x1f, 0xc0, 1, 2, 2);
        assert(razer_dock_exchange(&hid, &command_lock, channel, &request, &output, 2) == 0);
        assert(output.transaction_id.id == (channel ? 0x3f : 0x1f));
        assert(memcmp(&request, &original, sizeof(request)) == 0);
        finish_io(1);
    }
    const int errors[] = {-ENODEV, -ETIMEDOUT, -EPIPE, -ENOMEM, -EREMOTEIO, -EOPNOTSUPP, 1};
    for (int send = 0; send <= 1; ++send) {
        for (size_t e = 0; e < ARRAY_SIZE(errors); ++e) {
            struct step *step = enqueue(0x1f, 0xc0, 1, 2, 2);
            if (send) step->send_error = errors[e];
            else step->recv_error = errors[e];
            memset(&output, 0xa5, sizeof(output));
            assert(razer_dock_exchange(&hid, &command_lock, RAZER_DOCK_MOUSE, &request, &output, 2) == (errors[e] > 0 ? -EMSGSIZE : errors[e]));
            assert(all_bytes(&output, sizeof(output), 0));
            assert(receives == !send);
            finish_io(1);
        }
    }
    for (int mismatch = 0; mismatch < 5; ++mismatch) {
        struct step *step = enqueue(0x1f, 0xc0, 1, 2, 2);
        if (mismatch == 0) step->response.transaction_id.id = 0x3f;
        if (mismatch == 1) step->response.command_id.id = 0x85;
        if (mismatch == 2) step->response.protocol_type = 1;
        if (mismatch == 3) step->response.data_size = 1;
        if (mismatch != 4) step->response.crc = checksum(&step->response);
        else step->response.crc ^= 0x40;
        assert(razer_dock_exchange(&hid, &command_lock, RAZER_DOCK_MOUSE, &request, &output, 2) < 0);
        assert(all_bytes(&output, sizeof(output), 0));
        finish_io(1);
    }
    for (int invalid = 0; invalid < 12; ++invalid) {
        if (invalid == 0) dock.descriptor.idVendor = 0x0001;
        if (invalid == 1) dock.descriptor.idProduct = 0x00e8;
        if (invalid == 2) alt.desc.bInterfaceNumber = 1;
        if (invalid == 3) alt.desc.bInterfaceProtocol = 1;
        if (invalid == 4) hid.bus = 0;
        if (invalid == 5) hid.dev.parent = NULL;
        if (invalid == 6) intf.dev.parent = NULL;
        if (invalid == 7) request.data_size = 81;
        if (invalid == 8) request.protocol_type = 1;
        if (invalid == 9) request.remaining_packets = 1;
        if (invalid == 10) request.reserved = 1;
        if (invalid == 11) request.status = 2;
        assert(razer_dock_exchange(&hid, &command_lock, RAZER_DOCK_MOUSE, &request, &output, 2) < 0);
        assert(all_bytes(&output, sizeof(output), 0));
        finish_io(0);
        dock.descriptor.idVendor = 0x1532; dock.descriptor.idProduct = 0x00a4;
        alt.desc.bInterfaceNumber = 0; alt.desc.bInterfaceProtocol = 2;
        hid.bus = BUS_USB; hid.dev.parent = &intf.dev; intf.dev.parent = &dock.dev;
        request = original;
    }
    assert(razer_dock_exchange(&hid, NULL, RAZER_DOCK_MOUSE, &request, &output, 0) == -EINVAL);
    assert(razer_dock_exchange(NULL, &command_lock, RAZER_DOCK_MOUSE, &request, &output, 0) == -EINVAL);
    assert(razer_dock_exchange(&hid, &command_lock, 2, &request, &output, 0) == -EINVAL);
    assert(razer_dock_exchange(&hid, &command_lock, RAZER_DOCK_MOUSE, NULL, &output, 0) == -EINVAL);
    assert(razer_dock_exchange(&hid, &command_lock, RAZER_DOCK_MOUSE, &request, NULL, 0) == -EINVAL);
    assert(razer_dock_exchange(&hid, &command_lock, RAZER_DOCK_MOUSE, &request, &request, 0) == -EINVAL);
    assert(memcmp(&request, &original, sizeof(request)) == 0);
    finish_io(0);
}

static void test_slots(void)
{
    for (int count = 0; count < 256; ++count) {
        for (int size = 0; size <= 81; ++size) {
            struct razer_report response = { .data_size = size };
            struct razer_dock_slots output;
            memset(&output, 0xa5, sizeof(output));
            response.arguments[0] = count;
            for (int i = 0; i < 26; ++i) {
                response.arguments[1 + 3 * i] = 1;
                response.arguments[2 + 3 * i] = 0;
                response.arguments[3 + 3 * i] = 0xe8;
            }
            bool valid = count <= 26 && size <= 80 && size >= 1 + 3 * count;
            assert(razer_dock_decode_slots(&response, &output) == (valid ? 0 : -EMSGSIZE));
            if (valid) {
                assert(output.count == count);
                for (int i = 0; i < count; ++i) assert(output.slots[i].available && output.slots[i].pid == 0xe8);
            } else assert(all_bytes(&output, sizeof(output), 0xa5));
            ++cases;
        }
    }
    struct razer_report response = { .data_size = 7, .arguments = {2, 0, 0xff, 0xff, 0, 0, 0xe8} };
    struct razer_dock_slots output;
    assert(razer_dock_decode_slots(&response, &output) == 0);
    assert(output.count == 2 && !output.slots[0].available && output.slots[0].pid == 0xffff);
    assert(!output.slots[1].available && output.slots[1].pid == 0xe8);
    for (int i = 0; i < 2; ++i) {
        response.arguments[1] = i ? 2 : 1;
        memset(&output, 0xa5, sizeof(output));
        assert(razer_dock_decode_slots(&response, &output) == -EPROTO);
        assert(all_bytes(&output, sizeof(output), 0xa5));
        ++cases;
    }
    assert(razer_dock_decode_slots(NULL, &output) == -EINVAL);
    assert(razer_dock_decode_slots(&response, NULL) == -EINVAL);
    struct step *step = enqueue(0x3f, 0xbf, 0x1f, 4, 2);
    memcpy(step->response.arguments, (u8[]){1, 1, 0, 0xe8}, 4);
    step->response.crc = checksum(&step->response);
    assert(razer_dock_query_slots(&hid, &command_lock, &output) == 0 && output.slots[0].pid == 0xe8);
    finish_io(1);
    enqueue(0x3f, 0xbf, 0x1f, 4, 2)->recv_error = -ETIMEDOUT;
    memset(&output, 0xa5, sizeof(output));
    assert(razer_dock_query_slots(&hid, &command_lock, &output) == -ETIMEDOUT);
    assert(all_bytes(&output, sizeof(output), 0xa5));
    finish_io(1);
}

static void test_serial(void)
{
    char output[24];
    for (int length = 0; length <= 23; ++length) {
        for (size_t capacity = 0; capacity <= sizeof(output); ++capacity) {
            struct razer_report response = { .data_size = 24 };
            memset(response.arguments, 'A', length);
            memset(output, 0xa5, sizeof(output));
            int expected = length == 0 ? -ENODATA : length > 22 ? -EMSGSIZE : capacity <= (size_t)length ? -ENOSPC : 0;
            assert(razer_dock_decode_serial(&response, output, capacity) == expected);
            if (expected) assert(all_bytes(output, sizeof(output), 0xa5));
            else assert(strlen(output) == (size_t)length && output[length + 1] == (char)0xa5);
            ++cases;
        }
    }
    for (int byte = 1; byte < 256; ++byte) {
        struct razer_report response = { .data_size = 22, .arguments = {'A', byte} };
        bool valid = (byte >= 'A' && byte <= 'Z') || (byte >= '0' && byte <= '9');
        memset(output, 0xa5, sizeof(output));
        assert(razer_dock_decode_serial(&response, output, sizeof(output)) == (valid ? 0 : -EPROTO));
        if (!valid) assert(all_bytes(output, sizeof(output), 0xa5));
        ++cases;
    }
    struct step *step = enqueue(0x1f, 0x82, 22, 22, 2);
    memcpy(step->response.arguments, "XX1234567890123456789X", 22);
    step->response.crc = checksum(&step->response);
    assert(razer_dock_get_mouse_serial(&hid, &command_lock, output, sizeof(output)) == 0);
    assert(strcmp(output, "XX1234567890123456789X") == 0);
    finish_io(1);
    struct razer_report response = { .data_size = 0 };
    assert(razer_dock_decode_serial(&response, output, sizeof(output)) == -EMSGSIZE);
    assert(razer_dock_decode_serial(NULL, output, sizeof(output)) == -EINVAL);
    assert(razer_dock_decode_serial(&response, NULL, sizeof(output)) == -EINVAL);
    enqueue(0x1f, 0x82, 22, 22, 2)->send_error = -ENODEV;
    memset(output, 0xa5, sizeof(output));
    assert(razer_dock_get_mouse_serial(&hid, &command_lock, output, sizeof(output)) == -ENODEV);
    assert(all_bytes(output, sizeof(output), 0xa5));
    finish_io(1);
}

static void test_notifications(void)
{
    /* Allocate precisely the supplied size so ASan observes every boundary. */
    for (size_t size = 0; size <= 32; ++size) {
        for (int type = 0; type < 256; ++type) {
            u8 *data = malloc(size ? size : 1);
            assert(data);
            memset(data, 0, size);
            if (size) data[0] = 5;
            if (size > 1) data[1] = type;
            if (size > 2) data[2] = 3;
            struct razer_dock_event event;
            memset(&event, 0xa5, sizeof(event));
            int expected = !size ? 0 : size < 2 ? -EMSGSIZE : type != 2 && type != 9 ? 0 :
                           size > 16 || size < (type == 9 ? 3U : 6U) ? -EMSGSIZE : 1;
            assert(razer_dock_decode_notification(data, size, &event) == expected);
            if (expected != 1) assert(all_bytes(&event, sizeof(event), 0xa5));
            else if (type == 9) assert(event.type == RAZER_DOCK_EVENT_LINK && event.value.link == RAZER_DOCK_LINK_UP);
            else assert(event.type == RAZER_DOCK_EVENT_DPI && event.value.dpi.x == 768 && event.value.dpi.y == 0);
            free(data);
            ++cases;
        }
    }
    for (int state = 0; state < 256; ++state) {
        u8 data[16] = {5, 9, state};
        struct razer_dock_event event;
        memset(&event, 0xa5, sizeof(event));
        assert(razer_dock_decode_notification(data, sizeof(data), &event) == (state == 2 || state == 3 ? 1 : -EPROTO));
        if (state != 2 && state != 3) assert(all_bytes(&event, sizeof(event), 0xa5));
        ++cases;
    }
    struct razer_dock_event event;
    u8 dpi[] = {5, 2, 0xc3, 0x50, 0xc3, 0x50};
    assert(razer_dock_decode_notification(dpi, sizeof(dpi), &event) == 1);
    assert(event.value.dpi.x == 50000 && event.value.dpi.y == 50000);
    assert(razer_dock_decode_notification(NULL, 0, &event) == 0);
    assert(razer_dock_decode_notification(NULL, 3, &event) == -EINVAL);
    assert(razer_dock_decode_notification(dpi, sizeof(dpi), NULL) == -EINVAL);
    for (int tag = 0; tag < 256; ++tag) {
        u8 data[16] = {tag, 9, 3};
        if (tag != 5) assert(razer_dock_decode_notification(data, sizeof(data), &event) == 0);
        ++cases;
    }
}

static const u16 rates[] = {125, 500, 1000, 2000, 4000, 8000};
static const u8 hyper[] = {0x40, 0x10, 0x08, 0x04, 0x02, 0x01};
static const u8 plain[] = {0x08, 0x02, 0x01};

static void test_poll_decoding(void)
{
    struct razer_report empty = {0};
    u16 rate = 0xa5a5;
    assert(razer_dock_decode_poll_rate(NULL, 0, &rate) == -EINVAL);
    assert(razer_dock_decode_poll_rate(&empty, 2, &rate) == -EINVAL);
    assert(razer_dock_decode_poll_rate(&empty, 0, NULL) == -EINVAL);
    for (int family = 0; family < 2; ++family) {
        for (int size = 0; size <= 81; ++size) {
            for (int byte = 0; byte < 256; ++byte) {
                struct razer_report response = { .data_size = size };
                response.arguments[family == 0 ? 1 : 0] = byte;
                u16 output = 0xa5a5, expected_rate = 0;
                for (size_t r = 0; r < (family == 0 ? 6U : 3U); ++r)
                    if (byte == (family == 0 ? hyper[r] : plain[r])) expected_rate = rates[r];
                int expected = size > 80 || size < (family == 0 ? 2 : 1) ? -EMSGSIZE : expected_rate ? 0 : -ERANGE;
                assert(razer_dock_decode_poll_rate(&response, family, &output) == expected);
                assert(output == (expected ? 0xa5a5 : expected_rate));
                ++cases;
            }
        }
    }
}

static void test_poll_io(void)
{
    for (size_t r = 0; r < ARRAY_SIZE(rates); ++r) {
        struct step *read = enqueue(0x1f, 0xc0, 1, 2, 2);
        read->response.arguments[1] = hyper[r]; read->response.crc = checksum(&read->response);
        u16 observed = 0xa5a5;
        assert(razer_dock_get_poll_rate(&hid, &command_lock, &observed) == 0 && observed == rates[r]);
        finish_io(1);
        struct step *write = enqueue(0x1f, 0x40, 2, 0, 2);
        write->args[0] = 1; write->args[1] = hyper[r];
        read = enqueue(0x1f, 0xc0, 1, 2, 2);
        read->response.arguments[1] = hyper[r]; read->response.crc = checksum(&read->response);
        assert(razer_dock_set_poll_rate(&hid, &command_lock, rates[r]) == 0);
        assert(command_lock.locks == 1); /* ACK + readback are one serialized operation. */
        finish_io(2);
        enqueue(0x1f, 0xc0, 1, 0, 5);
        read = enqueue(0x1f, 0x85, 1, 1, 2);
        read->response.arguments[0] = plain[r % 3]; read->response.crc = checksum(&read->response);
        assert(razer_dock_get_poll_rate(&hid, &command_lock, &observed) == 0 && observed == rates[r % 3]);
        assert(command_lock.locks == 1);
        finish_io(2);
        write = enqueue(0x1f, 0x40, 2, 0, 5);
        write->args[0] = 1; write->args[1] = hyper[r];
        if (r < 3) {
            write = enqueue(0x1f, 0x05, 1, 0, 2); write->args[0] = plain[r];
            read = enqueue(0x1f, 0x85, 1, 1, 2);
            read->response.arguments[0] = plain[r]; read->response.crc = checksum(&read->response);
        }
        assert(razer_dock_set_poll_rate(&hid, &command_lock, rates[r]) == (r < 3 ? 0 : -EOPNOTSUPP));
        assert(command_lock.locks == 1);
        finish_io(r < 3 ? 3 : 1);
    }
    for (int rate = 0; rate <= 65535; ++rate) {
        bool valid = false;
        for (size_t r = 0; r < ARRAY_SIZE(rates); ++r) valid |= rate == rates[r];
        if (!valid) {
            assert(razer_dock_set_poll_rate(&hid, &command_lock, rate) == -EINVAL);
            finish_io(0);
        }
    }
}

static void test_poll_errors(void)
{
    /* Only an explicitly validated device-unsupported status permits fallback.
     * USB EOPNOTSUPP, corrupt replies and all other device errors must not retry.
     */
    const int errors[] = {-EOPNOTSUPP, -ETIMEDOUT, -EREMOTEIO, -ENODEV, -EPIPE};
    for (int write = 0; write <= 1; ++write) {
        for (int corruption = 0; corruption < 7; ++corruption) {
            struct step *step = enqueue(0x1f, write ? 0x40 : 0xc0, write ? 2 : 1, 0, 5);
            if (write) { step->args[0] = 1; step->args[1] = 0x10; }
            if (corruption == 0) step->response.transaction_id.id = 0x3f;
            if (corruption == 1) step->response.command_class = 1;
            if (corruption == 2) step->response.command_id.id ^= 1;
            if (corruption == 3) step->response.protocol_type = 1;
            if (corruption == 4) step->response.remaining_packets = 1;
            if (corruption == 5) step->response.reserved = 1;
            step->response.crc = checksum(&step->response);
            if (corruption == 6) step->response.crc ^= 1;
            u16 observed = 0xa5a5;
            assert((write ? razer_dock_set_poll_rate(&hid, &command_lock, 500) :
                    razer_dock_get_poll_rate(&hid, &command_lock, &observed)) == (corruption == 6 ? -EBADMSG : -EPROTO));
            assert(observed == 0xa5a5);
            finish_io(1);
        }
        for (int send = 0; send <= 1; ++send) {
            for (size_t e = 0; e < ARRAY_SIZE(errors); ++e) {
                struct step *step = enqueue(0x1f, write ? 0x40 : 0xc0, write ? 2 : 1, 2, 2);
                if (write) { step->args[0] = 1; step->args[1] = 0x10; }
                if (send) step->send_error = errors[e];
                else step->recv_error = errors[e];
                u16 observed = 0xa5a5;
                assert((write ? razer_dock_set_poll_rate(&hid, &command_lock, 500) :
                        razer_dock_get_poll_rate(&hid, &command_lock, &observed)) == errors[e]);
                assert(observed == 0xa5a5);
                finish_io(1);
            }
        }
        for (int status = 0; status < 256; ++status) {
            if (status == 2 || status == 5) continue;
            struct step *step = enqueue(0x1f, write ? 0x40 : 0xc0, write ? 2 : 1, 0, status);
            if (write) { step->args[0] = 1; step->args[1] = 0x10; }
            int expected = status == 1 ? -EBUSY : status == 4 ? -ETIMEDOUT : -EIO;
            u16 observed = 0xa5a5;
            assert((write ? razer_dock_set_poll_rate(&hid, &command_lock, 500) :
                    razer_dock_get_poll_rate(&hid, &command_lock, &observed)) == expected);
            assert(observed == 0xa5a5);
            finish_io(1);
        }
    }
    /* An ACK alone, wrong observation, or unsupported readback cannot be success. */
    for (int failure = 0; failure < 4; ++failure) {
        struct step *write = enqueue(0x1f, 0x40, 2, 0, 2);
        write->args[0] = 1; write->args[1] = 1;
        struct step *read = enqueue(0x1f, 0xc0, 1, 2, failure == 3 ? 5 : 2);
        read->response.arguments[1] = failure == 0 ? 2 : 0;
        if (failure == 2) read->recv_error = -ETIMEDOUT;
        read->response.crc = checksum(&read->response);
        int expected = failure == 0 ? -EIO : failure == 1 ? -ERANGE : failure == 2 ? -ETIMEDOUT : -EOPNOTSUPP;
        assert(razer_dock_set_poll_rate(&hid, &command_lock, 8000) == expected);
        finish_io(2);
    }
}

static void *setter_thread(void *data)
{
    (void)data;
    assert(razer_dock_set_poll_rate(&hid, &command_lock, 8000) == 0);
    return NULL;
}

static void *getter_thread(void *data)
{
    (void)data;
    contender = true;
    u16 observed = 0;
    assert(razer_dock_get_poll_rate(&hid, &command_lock, &observed) == 0 && observed == 8000);
    return NULL;
}

static void test_serialization(void)
{
    struct step *write = enqueue(0x1f, 0x40, 2, 0, 2);
    write->args[0] = 1; write->args[1] = 1;
    for (int i = 0; i < 2; ++i) {
        struct step *read = enqueue(0x1f, 0xc0, 1, 2, 2);
        read->response.arguments[1] = 1; read->response.crc = checksum(&read->response);
    }
    pause_ack = true;
    pthread_t setter, getter;
    assert(pthread_create(&setter, NULL, setter_thread, NULL) == 0);
    pthread_mutex_lock(&barrier);
    while (!ack_paused) pthread_cond_wait(&changed, &barrier);
    pthread_mutex_unlock(&barrier);
    assert(pthread_create(&getter, NULL, getter_thread, NULL) == 0);
    pthread_mutex_lock(&barrier);
    while (!contender_waiting) pthread_cond_wait(&changed, &barrier);
    /* The contender reached the real mutex while the ACK was blocked. */
    assert(cursor == 1 && sends == 1 && command_lock.locks == 1);
    release_ack = true;
    pthread_cond_broadcast(&changed);
    pthread_mutex_unlock(&barrier);
    assert(pthread_join(setter, NULL) == 0 && pthread_join(getter, NULL) == 0);
    assert(command_lock.locks == 2); /* One writer+readback operation, one reader. */
    finish_io(3);
}

int main(int argc, char **argv)
{
    const struct rlimit no_core = {0, 0};
    assert(setrlimit(RLIMIT_CORE, &no_core) == 0);
    assert(argc == 2);
    if (!strcmp(argv[1], "framing")) { test_reply_validation(); test_exchange(); }
    else if (!strcmp(argv[1], "decoding")) { test_slots(); test_serial(); test_notifications(); test_poll_decoding(); }
    else if (!strcmp(argv[1], "polling")) test_poll_io();
    else if (!strcmp(argv[1], "errors")) test_poll_errors();
    else if (!strcmp(argv[1], "serialization")) test_serialization();
    else assert(!"Unknown harness suite");
    reset();
    printf("%d fake dock protocol %s cases passed\n", cases, argv[1]);
    assert(pthread_mutex_destroy(&command_lock.native) == 0);
    return 0;
}
"""


class DockProtocolTest(unittest.TestCase):
    def run_harness(self, compiler_name):
        compiler = shutil.which(compiler_name)
        if compiler is None:
            self.skipTest(compiler_name + ' is required for dock protocol regressions')
        driver = Path(__file__).resolve().parents[2] / 'driver'
        common = (driver / 'razercommon.h').read_text()
        types = common[common.index('union transaction_id_union'):common.index('struct razer_argb_report')]
        definitions = '\n'.join(re.findall(r'^#define (?:USB_VENDOR_ID_RAZER|RAZER_CMD_\w+)[^\n]+', common, re.M))
        definitions += '\n' + re.search(r'^#define USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO[^\n]+', (driver / 'razeraccessory_driver.h').read_text(), re.M).group()
        header = re.sub(r'^#include[^\n]+', '', (driver / 'razeraccessory_dock.h').read_text(), flags=re.M)
        core = re.sub(r'^#include[^\n]+', '', (driver / 'razeraccessory_dock.c').read_text(), flags=re.M)
        functions = []
        for filename, names in [
            ('razercommon.c', ['razer_send_control_msg', 'razer_get_usb_response', 'razer_calculate_crc', 'get_razer_report', 'razer_report_matches']),
            ('razerchromacommon.c', ['razer_chroma_standard_get_serial', 'razer_chroma_misc_get_polling_rate', 'razer_chroma_misc_get_polling_rate2',
                                     'razer_chroma_misc_set_polling_rate', 'razer_chroma_misc_set_polling_rate2'])
        ]:
            source = (driver / filename).read_text()
            for name in names:
                match = re.search(r'^[^\n]+\b' + name + r'\([^\n]*\n\{.*?^\}', source, re.M | re.S)
                self.assertIsNotNone(match, name)
                functions.append(match.group())
        unit = '\n'.join([STUBS, definitions, types, header, FAKES, *functions, core, HARNESS])
        with tempfile.TemporaryDirectory(prefix='openrazer-dock-protocol-') as temporary:
            executable = Path(temporary) / 'dock-protocol'
            result = subprocess.run([compiler, '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                                     '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-pthread',
                                     '-x', 'c', '-', '-o', str(executable)], input=unit, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for suite in ('framing', 'decoding', 'polling', 'errors', 'serialization'):
                with self.subTest(suite=suite):
                    result = subprocess.run([str(executable), suite], cwd=temporary, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertRegex(result.stdout, r'\d+ fake dock protocol ' + suite + ' cases passed')
                    print(compiler_name + ': ' + result.stdout.strip())

    def test_protocol_with_gcc(self):
        self.run_harness('cc')

    def test_protocol_with_clang(self):
        self.run_harness('clang')
