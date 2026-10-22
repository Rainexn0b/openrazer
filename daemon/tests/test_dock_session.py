# SPDX-License-Identifier: GPL-2.0-or-later

"""Real dock sessions, protocol, state, and sysfs handlers against scripted USB."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from daemon.tests.test_dock_state import STUBS as STATE_STUBS


STUBS = STATE_STUBS + r"""
typedef unsigned int uint;
typedef unsigned long ulong;
#define WARN_ON(value) (!!(value))
#define WARN_ONCE(value, ...) (!!(value))
#define hid_warn(...) ((void)0)
#define HID_REQ_SET_REPORT 9
#define HID_REQ_GET_REPORT 1
#define USB_TYPE_CLASS 0x20
#define USB_RECIP_INTERFACE 1
#define USB_DIR_OUT 0
#define USB_DIR_IN 0x80
#define USB_CTRL_SET_TIMEOUT 5000
#define sysfs_emit(buf, ...) snprintf(buf, 256, __VA_ARGS__)
#define sysfs_emit_at(buf, at, ...) snprintf((buf) + (at), 256 - (at), __VA_ARGS__)
static int clamp(int value, int low, int high) { return value < low ? low : value > high ? high : value; }
#define printk(...) ((void)0)
#define KERN_ALERT ""
struct device_attribute { struct { const char *name; } attr; };
static void *dev_get_drvdata(struct device *dev) { return dev->driver_data; }
static _Thread_local bool held;
static struct mutex *physical_lock;
static void lock_entered(struct mutex *lock) { if (lock == physical_lock) { assert(!held); held = true; } }
static void lock_leaving(struct mutex *lock) { if (lock == physical_lock) { assert(held); held = false; } }
"""

IO = r"""
struct step {
    u8 transaction, command, size, args[80], command_class;
    struct razer_report response;
    int send_error, recv_error;
};
static struct step steps[32];
static size_t queued, cursor;
static int sends, receives, waits;
static void (*after_reply)(size_t);
static struct usb_device *expected_usb;
static u8 checksum(const struct razer_report *report)
{
    const u8 *bytes = (const u8 *)report; u8 sum = 0;
    for (size_t i = 2; i < 88; ++i) sum ^= bytes[i];
    return sum;
}
static void fsleep(ulong wait) { assert(held && !spin_depth && wait == 31000); ++waits; }
static int usb_control_msg_send(struct usb_device *usb, int endpoint, int request, int type, int value,
                                u16 index, const void *data, u16 size, int timeout, int flags)
{
    assert(held && !spin_depth && !registry_depth && usb == expected_usb);
    assert(endpoint == 0 && request == 9 && type == 0x21 && value == 0x300 && index == 0 && size == 90 && timeout == 5000 && flags == 0);
    assert(cursor < queued);
    const struct razer_report *wire = data; struct step *next = &steps[cursor];
    assert(wire->transaction_id.id == next->transaction && wire->command_class == next->command_class && wire->command_id.id == next->command);
    assert(wire->data_size == next->size && wire->crc == checksum(wire));
    assert(memcmp(wire->arguments, next->args, sizeof(next->args)) == 0);
    ++sends;
    if (next->send_error) { ++cursor; return next->send_error; }
    return 0;
}
static int usb_control_msg_recv(struct usb_device *usb, int endpoint, int request, int type, int value,
                                u16 index, void *data, u16 size, int timeout, int flags)
{
    assert(held && usb == expected_usb && endpoint == 0 && request == 1 && type == 0xa1);
    assert(value == 0x300 && index == 0 && size == 90 && timeout == 5000 && flags == 0);
    assert(cursor < queued);
    struct step *next = &steps[cursor++]; ++receives;
    memcpy(data, &next->response, sizeof(next->response));
    if (after_reply) after_reply(cursor);
    return next->recv_error;
}
"""

HARNESS = r"""
static void kfree(void *ptr)
{
    struct razer_dock_state *state = ptr;
    assert(!registry_depth && !spin_depth && !state->control && !state->source && !state->snapshot.active);
    assert(!state->entry.next && !state->work.pending && !state->work.running);
    assert(pthread_mutex_destroy(&state->lifecycle.native) == 0);
    assert(pthread_mutex_destroy(&state->notify_lock.native) == 0);
    assert(pthread_mutex_destroy(&state->lock.native) == 0);
    assert(pthread_mutex_destroy(&state->work.lock) == 0);
    assert(pthread_cond_destroy(&state->work.done) == 0);
    ++frees; free(ptr);
}
struct fixture {
    struct usb_device usb;
    struct usb_host_interface alt[2];
    struct usb_host_endpoint endpoint;
    struct usb_interface intf[2];
    struct hid_device hid[2];
    struct razer_accessory_device device;
};
static struct fixture f;
static const char *serial_a = "AA123456", *serial_b = "BB123456";
static struct razer_dock_snapshot snapshot(void)
{
    struct razer_dock_snapshot value; razer_dock_state_snapshot(f.device.dock, &value); return value;
}
static void notify(struct hid_device *hid, const struct razer_dock_snapshot *value, unsigned int changes)
{
    assert(hid == &f.hid[0] && value->active && changes && !held && !spin_depth);
}
static void setup(void)
{
    memset(&f, 0, sizeof(f));
    memset(steps, 0, sizeof(steps)); queued = cursor = sends = receives = waits = 0; after_reply = NULL;
    f.usb.descriptor.idVendor = 0x1532; f.usb.descriptor.idProduct = 0xa4; atomic_init(&f.usb.dev.refs, 1);
    for (int i = 0; i < 2; ++i) {
        f.intf[i].cur_altsetting = &f.alt[i]; f.intf[i].dev.parent = &f.usb.dev;
        f.alt[i].desc.bInterfaceNumber = i; f.alt[i].desc.bInterfaceProtocol = i ? 0 : 2;
        f.hid[i].dev.parent = &f.intf[i].dev; f.hid[i].bus = BUS_USB; atomic_init(&f.hid[i].dev.refs, 1);
    }
    f.endpoint.desc = (struct usb_endpoint_descriptor){0x82, 3};
    f.alt[1].endpoint = &f.endpoint; f.alt[1].desc.bNumEndpoints = 1;
    f.device.hdev = &f.hid[0]; f.device.dock_role = RAZER_DOCK_INTERFACE_CONTROL;
    f.device.dock_ready = true; f.hid[0].dev.driver_data = &f.device;
    mutex_init(&f.device.lock); physical_lock = &f.device.lock; expected_usb = &f.usb;
    f.device.dock = razer_dock_state_get(&f.usb); assert(!IS_ERR(f.device.dock));
    assert(razer_dock_state_bind(f.device.dock, &f.hid[0], notify) == 0);
    assert(razer_dock_state_source_bind(f.device.dock, &f.hid[1]) == 0);
}
static void finish(int expected)
{
    assert(cursor == queued && sends == expected && waits == sends && receives <= sends && !held);
    run_work(&f.device.dock->work);
    if (f.device.dock->source) assert(razer_dock_state_source_unbind(f.device.dock, &f.hid[1]) == 0);
    if (f.device.dock->control) assert(razer_dock_state_unbind(f.device.dock, &f.hid[0]) == 0);
    razer_dock_state_put(f.device.dock);
    assert(atomic_load(&f.usb.dev.refs) == 1 && atomic_load(&f.hid[0].dev.refs) == 1 && atomic_load(&f.hid[1].dev.refs) == 1);
    assert(pthread_mutex_destroy(&f.device.lock.native) == 0);
    ++cases;
}
static struct step *enqueue(u8 tx, u8 command, u8 size, u8 response_size, u8 status)
{
    assert(queued < ARRAY_SIZE(steps));
    struct step *step = &steps[queued++]; step->transaction = tx; step->command = command; step->size = size;
    step->response.transaction_id.id = tx; step->response.command_id.id = command;
    step->response.data_size = response_size; step->response.status = status;
    step->response.crc = checksum(&step->response); return step;
}
static void status_step(void)
{
    struct step *step = enqueue(0x3f, 0xbf, 31, 4, 2);
    memcpy(step->response.arguments, (u8[]){1, 1, 0, 0xe8}, 4); step->response.crc = checksum(&step->response);
}
static void serial_step(const char *text)
{
    struct step *step = enqueue(0x1f, 0x82, 22, 22, 2);
    memcpy(step->response.arguments, text, strlen(text)); step->response.crc = checksum(&step->response);
}
static void verification(const char *text)
{
    status_step(); serial_step(text); status_step(); serial_step(text); status_step();
}
static void poll_step(u8 code, bool plain)
{
    struct step *step = enqueue(0x1f, plain ? 0x85 : 0xc0, 1, plain ? 1 : 2, 2);
    step->response.arguments[plain ? 0 : 1] = code; step->response.crc = checksum(&step->response);
}
static void write_step(u8 code, bool plain, u8 status)
{
    struct step *step = enqueue(0x1f, plain ? 0x05 : 0x40, plain ? 1 : 2, 0, status);
    if (plain) step->args[0] = code;
    else { step->args[0] = 1; step->args[1] = code; }
}
static struct razer_dock_poll_target seed(const char *text, u16 rate)
{
    struct razer_report inventory = { .data_size = 4, .arguments = {1, 1, 0, 0xe8} };
    struct razer_report serial = { .data_size = 22 };
    memcpy(serial.arguments, text, strlen(text));
    struct razer_dock_snapshot identity;
    assert(razer_dock_state_confirm(f.device.dock, snapshot().token, &inventory, &serial, &inventory, &identity) == 0);
    struct razer_dock_poll_target target = {.token = identity.token, .rate = rate};
    memcpy(target.serial, identity.serial, sizeof(target.serial)); return target;
}
static bool unchanged(const void *data, size_t size)
{
    const u8 *bytes = data; for (size_t i = 0; i < size; ++i) if (bytes[i] != 0xa5) return false; return true;
}
static void test_parser(void)
{
    const u16 allowed[] = {125, 500, 1000, 2000, 4000, 8000};
    for (int rate = 0; rate <= 65535; ++rate) {
        char text[128]; int length = snprintf(text, sizeof(text), "1:1:2:1:00e8:AA123456:%d\n", rate);
        struct razer_dock_poll_target target; memset(&target, 0xa5, sizeof(target));
        bool valid = false; for (size_t i = 0; i < ARRAY_SIZE(allowed); ++i) valid |= rate == allowed[i];
        assert(razer_dock_parse_poll_target(text, length, &target) == (valid ? 0 : -EINVAL));
        if (valid) assert(target.token.instance == 1 && target.token.generation == 2 && target.rate == rate && !strcmp(target.serial, serial_a));
        else assert(unchanged(&target, sizeof(target)));
        ++cases;
    }
    const char *bad[] = {"8000", "", "1:1:2:1:00e8:AA123456:8000:extra", "2:1:2:1:00e8:AA123456:8000",
        "1:0:2:1:00e8:AA123456:8000", "1:+1:2:1:00e8:AA123456:8000", "1:01:2:1:00e8:AA123456:8000",
        "1:1:2:2:00e8:AA123456:8000", "1:1:2:1:00a4:AA123456:8000", "1:1:2:1:00e8:aa123456:8000",
        "1:1:2:1:00e8::8000", "1:1:2:1:00e8:AA123456:8000\n\n", "1:1:2:1:00e8:AA123456:8000\r\n",
        "1:1:2:1:00e8:AA123456: 8000", "1:1:2:1:00e8:AA123456:65536", "1:1:2:1:00e8:AA123456:08000"};
    for (size_t i = 0; i < ARRAY_SIZE(bad); ++i) {
        struct razer_dock_poll_target target; memset(&target, 0xa5, sizeof(target));
        assert(razer_dock_parse_poll_target(bad[i], strlen(bad[i]), &target) < 0 && unchanged(&target, sizeof(target))); ++cases;
    }
    struct razer_dock_poll_target target;
    const char *max = "1:18446744073709551615:18446744073709551615:1:00e8:AA123456:8000";
    assert(razer_dock_parse_poll_target(max, strlen(max), &target) == 0 && target.token.instance == U64_MAX);
    const char *overflow = "1:18446744073709551616:2:1:00e8:AA123456:8000";
    assert(razer_dock_parse_poll_target(overflow, strlen(overflow), &target) == -ERANGE);
    assert(razer_dock_parse_poll_target(max, strlen(max) + 1, &target) == -EINVAL);
    assert(razer_dock_parse_poll_target(NULL, 5, &target) == -EINVAL);
    assert(razer_dock_parse_poll_target(max, strlen(max), NULL) == -EINVAL);
}
static void test_success(void)
{
    setup(); verification(serial_a);
    char output[256], expected[256];
    ssize_t count = razer_attr_read_mouse_identity(&f.hid[0].dev, NULL, output);
    struct razer_dock_snapshot identity = snapshot();
    snprintf(expected, sizeof(expected), "1:%llu:%llu:1:00e8:%s\n", (unsigned long long)identity.token.instance,
             (unsigned long long)identity.token.generation, serial_a);
    assert(count == (ssize_t)strlen(expected) && !strcmp(output, expected) && identity.identity_valid);
    finish(5);
    const u16 rates[] = {125, 500, 1000, 2000, 4000, 8000};
    const u8 codes[] = {0x40, 0x10, 8, 4, 2, 1}, plain[] = {8, 2, 1};
    for (size_t r = 0; r < ARRAY_SIZE(rates); ++r) {
        for (int fallback = 0; fallback < 2; ++fallback) {
            setup(); verification(serial_a);
            if (fallback) enqueue(0x1f, 0xc0, 1, 0, 5);
            poll_step(fallback ? plain[r % 3] : codes[r], fallback); verification(serial_a);
            assert(razer_attr_read_mouse_poll_rate(&f.hid[0].dev, NULL, output) > 0);
            identity = snapshot();
            snprintf(expected, sizeof(expected), "1:%llu:%llu:1:00e8:%s:%u\n", (unsigned long long)identity.token.instance,
                     (unsigned long long)identity.token.generation, serial_a, rates[fallback ? r % 3 : r]);
            assert(!strcmp(output, expected)); finish(fallback ? 12 : 11);
            setup(); struct razer_dock_poll_target target = seed(serial_a, rates[r]);
            verification(serial_a); write_step(codes[r], false, fallback ? 5 : 2);
            if (!fallback || r < 3) {
                if (fallback) write_step(plain[r], true, 2);
                poll_step(fallback ? plain[r] : codes[r], fallback); verification(serial_a);
            }
            snprintf(output, sizeof(output), "1:%llu:%llu:1:00e8:%s:%u\n", (unsigned long long)target.token.instance,
                     (unsigned long long)target.token.generation, target.serial, target.rate);
            ssize_t result = razer_attr_write_mouse_poll_rate(&f.hid[0].dev, NULL, output, strlen(output));
            assert(result == (fallback && r >= 3 ? -EOPNOTSUPP : (ssize_t)strlen(output)));
            finish(fallback ? r < 3 ? 13 : 6 : 12);
        }
    }
}
static void test_failures(void)
{
    for (int position = 0; position < 5; ++position) {
        for (int error = 0; error < 6; ++error) {
            setup(); seed(serial_a, 8000); verification(serial_a); queued = position + 1;
            int expected;
            if (error == 0) { steps[position].recv_error = -ETIMEDOUT; expected = -ETIMEDOUT; }
            else if (error == 1) { steps[position].send_error = -EPIPE; expected = -EPIPE; }
            else if (error == 2) { steps[position].response.crc ^= 1; expected = -EBADMSG; }
            else {
                steps[position].response.status = error == 3 ? 1 : error == 4 ? 5 : 3;
                steps[position].response.crc = checksum(&steps[position].response);
                expected = error == 3 ? -EBUSY : error == 4 ? -EOPNOTSUPP : -EIO;
            }
            struct razer_dock_snapshot output; memset(&output, 0xa5, sizeof(output));
            assert(razer_dock_session_identity(&f.hid[0], &f.device.lock, f.device.dock, &output) == expected);
            assert(unchanged(&output, sizeof(output)) && !snapshot().identity_valid && snapshot().link == RAZER_DOCK_LINK_UNKNOWN);
            finish(position + 1);
        }
    }
    for (int wrong = 0; wrong < 5; ++wrong) {
        setup(); status_step();
        if (wrong == 0) steps[0].response.arguments[0] = 0;
        if (wrong == 1) steps[0].response.arguments[1] = 0;
        if (wrong == 2) steps[0].response.arguments[3] = 0x99;
        if (wrong == 3) steps[0].response.data_size = 3;
        if (wrong == 4) steps[0].response.arguments[1] = 2;
        steps[0].response.crc = checksum(&steps[0].response);
        struct razer_dock_snapshot identity;
        assert(razer_dock_session_identity(&f.hid[0], &f.device.lock, f.device.dock, &identity) < 0);
        finish(1); /* No serial relay command to offline, unknown or malformed slot. */
    }
    setup(); status_step(); serial_step(serial_a); status_step(); serial_step(serial_b);
    struct razer_dock_snapshot identity;
    assert(razer_dock_session_identity(&f.hid[0], &f.device.lock, f.device.dock, &identity) == -ESTALE);
    finish(4); /* Stop immediately when the two serial reads disagree. */
    for (int write = 0; write < 2; ++write) {
        setup(); struct razer_dock_poll_target target = seed(serial_a, 8000);
        verification(serial_a);
        if (write) write_step(1, false, 2);
        poll_step(1, false); status_step(); serial_step(serial_b);
        u16 observed = 0xa5a5; memset(&identity, 0xa5, sizeof(identity));
        assert((write ? razer_dock_session_set_poll(&f.hid[0], &f.device.lock, f.device.dock, &target) :
                razer_dock_session_get_poll(&f.hid[0], &f.device.lock, f.device.dock, &identity, &observed)) == -ESTALE);
        assert(unchanged(&identity, sizeof(identity)) && observed == 0xa5a5 && !snapshot().identity_valid);
        finish(write ? 9 : 8); /* ACK/readback do not override a changed serial. */
    }
    for (int fault = 0; fault < 3; ++fault) {
        setup(); struct razer_dock_poll_target target = seed(serial_a, 8000);
        if (fault == 0) ++target.token.generation;
        if (fault == 1) strcpy(target.serial, serial_b);
        if (fault == 2) target.rate = 250;
        assert(razer_dock_session_set_poll(&f.hid[0], &f.device.lock, f.device.dock, &target) < 0);
        assert(snapshot().identity_valid); finish(0);
    }
    setup(); seed(serial_a, 8000);
    assert(razer_dock_session_identity(&f.hid[1], &f.device.lock, f.device.dock, &identity) == -ENODEV);
    u16 observed;
    assert(razer_dock_session_get_poll(&f.hid[1], &f.device.lock, f.device.dock, &identity, &observed) == -ENODEV);
    assert(snapshot().identity_valid); finish(0);
    for (int write = 0; write < 2; ++write) {
        for (int position = 5; position < (write ? 12 : 11); ++position) {
            for (int fault = 0; fault < 3; ++fault) {
                setup(); struct razer_dock_poll_target target = seed(serial_a, 8000);
                verification(serial_a); if (write) write_step(1, false, 2); poll_step(1, false); verification(serial_a);
                queued = position + 1;
                if (fault == 0) steps[position].recv_error = -ETIMEDOUT;
                if (fault == 1) steps[position].response.crc ^= 1;
                if (fault == 2) steps[position].send_error = -EOPNOTSUPP;
                u16 observed = 0xa5a5; memset(&identity, 0xa5, sizeof(identity));
                int expected = fault == 0 ? -ETIMEDOUT : fault == 1 ? -EBADMSG : -EOPNOTSUPP;
                assert((write ? razer_dock_session_set_poll(&f.hid[0], &f.device.lock, f.device.dock, &target) :
                        razer_dock_session_get_poll(&f.hid[0], &f.device.lock, f.device.dock, &identity, &observed)) == expected);
                assert(unchanged(&identity, sizeof(identity)) && observed == 0xa5a5 && !snapshot().identity_valid);
                finish(position + 1);
            }
        }
    }
    for (int fault = 0; fault < 2; ++fault) {
        setup(); struct razer_dock_poll_target target = seed(serial_a, 8000);
        verification(serial_a); write_step(1, false, 2); poll_step(fault ? 2 : 0, false);
        assert(razer_dock_session_set_poll(&f.hid[0], &f.device.lock, f.device.dock, &target) == (fault ? -EIO : -ERANGE));
        assert(!snapshot().identity_valid);
        assert(razer_dock_session_set_poll(&f.hid[0], &f.device.lock, f.device.dock, &target) == -ESTALE);
        finish(7); /* No rewrite/retry and no success without the exact observed rate. */
    }
}
static size_t trigger;
static int action;
static void change_route(size_t position)
{
    if (position != trigger) return;
    if (action == 0) {
        u8 down[16] = {5, 9, 2};
        assert(razer_dock_state_source_report(f.device.dock, &f.hid[1], down, sizeof(down)) == 1);
    } else if (action == 1) {
        assert(razer_dock_state_source_unbind(f.device.dock, &f.hid[1]) == 0);
    } else if (action == 2) {
        assert(razer_dock_state_unbind(f.device.dock, &f.hid[0]) == 0);
    } else {
        assert(razer_dock_state_invalidate(f.device.dock, snapshot().token) == 0); seed(serial_b, 8000);
    }
}
static void test_fences(void)
{
    for (action = 0; action < 4; ++action) {
        for (trigger = 1; trigger <= 12; ++trigger) {
            setup(); struct razer_dock_poll_target target = seed(serial_a, 8000);
            verification(serial_a); write_step(1, false, 2); poll_step(1, false); verification(serial_a);
            queued = trigger; after_reply = change_route;
            assert(razer_dock_session_set_poll(&f.hid[0], &f.device.lock, f.device.dock, &target) < 0);
            if (action == 0) assert(snapshot().link == RAZER_DOCK_LINK_DOWN);
            if (action == 3) assert(snapshot().identity_valid && !strcmp(snapshot().serial, serial_b));
            finish(trigger); /* No next exchange, no write retry, no stale persistence. */
        }
    }
    setup(); struct razer_dock_poll_target target = seed(serial_a, 500);
    verification(serial_a); write_step(0x10, false, 5); trigger = 6; action = 0; after_reply = change_route;
    assert(razer_dock_session_set_poll(&f.hid[0], &f.device.lock, f.device.dock, &target) == -ESTALE);
    finish(6); /* No fallback after a validated unsupported reply on a retired route. */
    setup(); u8 down[16] = {5, 9, 2};
    assert(razer_dock_state_source_report(f.device.dock, &f.hid[1], down, sizeof(down)) == 1);
    struct razer_dock_snapshot identity;
    assert(razer_dock_session_identity(&f.hid[0], &f.device.lock, f.device.dock, &identity) == -ENODEV);
    assert(snapshot().link == RAZER_DOCK_LINK_DOWN); finish(0);
    setup(); assert(razer_dock_state_source_unbind(f.device.dock, &f.hid[1]) == 0);
    assert(razer_dock_session_identity(&f.hid[0], &f.device.lock, f.device.dock, &identity) == -EAGAIN); finish(0);
    setup(); f.device.dock_ready = false; char text[256];
    assert(razer_attr_read_mouse_identity(&f.hid[0].dev, NULL, text) == -EAGAIN);
    assert(razer_attr_read_mouse_poll_rate(&f.hid[0].dev, NULL, text) == -EAGAIN);
    assert(razer_attr_write_mouse_poll_rate(&f.hid[0].dev, NULL, "8000", 4) == -EINVAL); finish(0);
    for (int up = 0; up < 2; ++up) {
        setup();
        if (up) {
            u8 report[16] = {5, 9, 3};
            assert(razer_dock_state_source_report(f.device.dock, &f.hid[1], report, sizeof(report)) == 1);
        }
        struct razer_dock_poll_target unknown = {.token = snapshot().token, .rate = 8000};
        strcpy(unknown.serial, serial_a);
        assert(razer_dock_session_set_poll(&f.hid[0], &f.device.lock, f.device.dock, &unknown) == -ENODATA);
        assert(!snapshot().identity_valid); finish(0);
    }
}
static int deferred_result;
static void *queued_reader(void *unused)
{
    (void)unused; teardown_thread = true;
    struct razer_dock_snapshot identity;
    deferred_result = razer_dock_session_identity(&f.hid[0], &f.device.lock, f.device.dock, &identity);
    return NULL;
}
static void test_queued(void)
{
    setup(); seed(serial_a, 8000); watched_mutex = &f.device.lock;
    mutex_lock(&f.device.lock);
    pthread_t reader; assert(pthread_create(&reader, NULL, queued_reader, NULL) == 0);
    pthread_mutex_lock(&barrier);
    while (!reached_mutex) pthread_cond_wait(&changed, &barrier);
    pthread_mutex_unlock(&barrier);
    assert(razer_dock_state_invalidate(f.device.dock, snapshot().token) == 0); seed(serial_b, 8000);
    mutex_unlock(&f.device.lock);
    assert(pthread_join(reader, NULL) == 0 && deferred_result == -ESTALE);
    assert(snapshot().identity_valid && !strcmp(snapshot().serial, serial_b));
    watched_mutex = NULL; finish(0);
}
int main(int argc, char **argv)
{
    const struct rlimit no_core = {0, 0}; assert(setrlimit(RLIMIT_CORE, &no_core) == 0); assert(argc == 2);
    registry_mutex = &razer_dock_states_lock; after_mutex_lock = lock_entered; before_mutex_unlock = lock_leaving;
    (void)razer_attr_read_mouse_setting; (void)razer_attr_write_mouse_setting;
    if (!strcmp(argv[1], "parser")) test_parser();
    else if (!strcmp(argv[1], "success")) test_success();
    else if (!strcmp(argv[1], "failures")) test_failures();
    else if (!strcmp(argv[1], "fences")) test_fences();
    else if (!strcmp(argv[1], "queued")) test_queued();
    else assert(!"Unknown harness suite");
    assert(allocations == frees && !held && !spin_depth && !registry_depth && razer_dock_states.next == &razer_dock_states);
    (void)work_paused; (void)cancel_waiting; (void)cancel_calls;
    printf("%d fake dock session %s cases passed\n", cases, argv[1]); return 0;
}
"""


class DockSessionTest(unittest.TestCase):
    harness = HARNESS
    suites = ('parser', 'success', 'failures', 'fences', 'queued')

    def run_harness(self, compiler_name):
        compiler = shutil.which(compiler_name)
        if compiler is None:
            self.skipTest(compiler_name + ' is required for dock session regressions')
        driver = Path(__file__).resolve().parents[2] / 'driver'
        common = (driver / 'razercommon.h').read_text()
        types = common[common.index('struct razer_rgb'):common.index('struct razer_argb_report')]
        definitions = '\n'.join(re.findall(r'^#define (?:USB_VENDOR_ID_RAZER|RAZER_CMD_\w+|VARSTORE|ZERO_LED|BACKLIGHT_LED|SCROLL_WHEEL_LED|LOGO_LED)[^\n]+', common, re.M))
        accessory = (driver / 'razeraccessory_driver.h').read_text()
        definitions += '\n' + re.search(r'^#define USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO[^\n]+', accessory, re.M).group()
        definitions += '\n' + re.search(r'^#define RAZER_ACCESSORY_MAX_ATTRIBUTES[^\n]+', accessory, re.M).group()
        private = re.search(r'struct razer_accessory_device \{.*?^\};', accessory, re.M | re.S).group()
        headers = '\n'.join(re.sub(r'^#include[^\n]+', '', (driver / name).read_text(), flags=re.M)
                            for name in ('razeraccessory_dock.h', 'razeraccessory_dock_state.h', 'razeraccessory_dock_settings.h', 'razeraccessory_dock_session.h'))
        helpers = []
        for filename, names in [
            ('razercommon.c', ['razer_send_control_msg', 'razer_get_usb_response', 'razer_calculate_crc', 'get_razer_report', 'razer_report_matches']),
            ('razerchromacommon.c', ['razer_chroma_standard_get_serial', 'razer_chroma_misc_get_polling_rate', 'razer_chroma_misc_get_polling_rate2',
                                     'razer_chroma_misc_set_polling_rate', 'razer_chroma_misc_set_polling_rate2',
                                     'razer_chroma_misc_get_dpi_xy', 'razer_chroma_misc_set_dpi_xy', 'razer_chroma_misc_get_dpi_stages', 'razer_chroma_misc_set_dpi_stages',
                                     'razer_chroma_misc_get_scroll_mode_v2', 'razer_chroma_misc_set_scroll_mode_v2', 'razer_chroma_misc_get_scroll_acceleration',
                                     'razer_chroma_misc_set_scroll_acceleration', 'razer_chroma_misc_get_scroll_smart_reel', 'razer_chroma_misc_set_scroll_smart_reel_naga_v3_pro',
                                     'razer_chroma_extended_matrix_effect_base', 'razer_chroma_extended_matrix_effect_none', 'razer_chroma_extended_matrix_effect_static',
                                     'razer_chroma_extended_matrix_effect_spectrum', 'razer_chroma_extended_matrix_effect_wave', 'razer_chroma_extended_matrix_effect_reactive',
                                     'razer_chroma_extended_matrix_effect_breathing_random', 'razer_chroma_extended_matrix_effect_breathing_single', 'razer_chroma_extended_matrix_effect_breathing_dual',
                                     'razer_chroma_extended_matrix_brightness', 'razer_chroma_extended_matrix_get_brightness', 'razer_chroma_extended_matrix_effect_custom_frame',
                                     'razer_chroma_extended_matrix_set_custom_frame2', 'razer_naga_trinity_effect_static'])
        ]:
            source = (driver / filename).read_text()
            for name in names:
                match = re.search(r'^[^\n]+\b' + name + r'\([^\n]*\n\{.*?^\}', source, re.M | re.S)
                self.assertIsNotNone(match, name)
                helpers.append(match.group())
        core = '\n'.join(re.sub(r'^#include[^\n]+', '', (driver / name).read_text(), flags=re.M)
                         for name in ('razeraccessory_dock.c', 'razeraccessory_dock_state.c', 'razeraccessory_dock_settings.c', 'razeraccessory_dock_session.c'))
        source = (driver / 'razeraccessory_driver.c').read_text()
        readers = []
        for name in ('razer_accessory_dock_ready', 'razer_attr_read_mouse_identity', 'razer_attr_read_mouse_poll_rate', 'razer_attr_write_mouse_poll_rate',
                     'razer_accessory_setting_kind', 'razer_attr_read_mouse_setting', 'razer_attr_write_mouse_setting'):
            match = re.search(r'^static [^\n]+\b' + name + r'\([^\n]*\n\{.*?^\}', source, re.M | re.S)
            self.assertIsNotNone(match, name)
            readers.append(match.group())
        # Generic setting handlers are referenced by the extension harness below;
        # the base harness also checks lookup without doing additional I/O.
        unit = '\n'.join([STUBS, definitions, types, headers, private, IO, *helpers, core, *readers, self.harness])
        with tempfile.TemporaryDirectory(prefix='openrazer-dock-session-') as temporary:
            executable = Path(temporary) / 'dock-session'
            result = subprocess.run([compiler, '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                                     '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-ftrivial-auto-var-init=pattern', '-pthread',
                                     '-x', 'c', '-', '-o', str(executable)], input=unit, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for suite in self.suites:
                with self.subTest(suite=suite):
                    result = subprocess.run([str(executable), suite], cwd=temporary, capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertRegex(result.stdout, r'\d+ fake dock (?:session|settings) ' + suite + ' cases passed')
                    print(compiler_name + ': ' + result.stdout.strip())

    def test_session_with_gcc(self):
        self.run_harness('cc')

    def test_session_with_clang(self):
        self.run_harness('clang')
