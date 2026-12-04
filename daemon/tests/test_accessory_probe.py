# SPDX-License-Identifier: GPL-2.0-or-later

"""Compile real accessory lifetime code with fake HID/sysfs, never device I/O."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from daemon.tests.test_dock_state import STUBS as STATE_STUBS


STUBS = STATE_STUBS + r"""
#define USB_INTERFACE_PROTOCOL_KEYBOARD 1
#define HID_CONNECT_DEFAULT 0
#define EV_KEY 1
#define KEY_PROG1 148
#define hid_err(...) ((void)0)
#define hid_info(...) ((void)0)
#define kzalloc_obj(value) fake_kzalloc(sizeof(value))
#define interface_to_usbdev(intf) ((intf)->usb)
#define sysfs_emit(buf, ...) snprintf(buf, 128, __VA_ARGS__)
#define __set_bit(bit, array) ((array)[(bit) / 64] |= 1UL << ((bit) % 64))
struct hid_device_id { int unused; };
struct hid_report { int unused; };
struct hid_field { int unused; };
struct hid_usage { int unused; };
struct input_dev { unsigned long evbit[1], keybit[3]; struct binding *binding; };
struct hid_input { struct input_dev *input; };
struct device_attribute { int index; };
"""

FAKES = r"""
struct binding {
    struct hid_device hdev;
    struct usb_host_interface alt;
    struct usb_host_endpoint endpoint;
    struct usb_interface intf;
    struct input_dev input;
    void *private;
    bool present[ATTR_COUNT], inherited[ATTR_COUNT], started, fail_alloc;
    int created[ATTR_COUNT], created_count, removed_count;
    int alloc_calls, free_calls, create_calls, mode_calls, parse_calls, start_calls, stop_calls, suspend_calls;
    int fail_create, create_error, mode_error, parse_error, start_error, key_calls, sync_calls;
    int open_error, open_calls, close_calls, notify_calls;
    bool opened, block_notify, notify_active, release_notify, fail_shared;
    atomic_int reader_calls;
    pthread_mutex_t barrier;
    pthread_cond_t changed;
    bool read_active, release_read, removing, block_raw, raw_active, release_raw, stopping;
};
static struct binding *bindings[8];
static _Thread_local struct binding *alloc_owner;
static int max_attributes, dock_attribute_count;
static _Thread_local bool raw_callback;

static void *dev_get_drvdata(struct device *dev) { return dev->driver_data; }
static void dev_set_drvdata(struct device *dev, void *data) { dev->driver_data = data; }
static void *hid_get_drvdata(struct hid_device *hdev) { return dev_get_drvdata(&hdev->dev); }
static struct usb_device *usb_for(struct binding *b) { return b->intf.usb; }

static int expected_protocol(unsigned short pid)
{
    switch (pid) {
    case USB_DEVICE_ID_RAZER_CORE:
    case USB_DEVICE_ID_RAZER_KRAKEN_KITTY_EDITION:
    case USB_DEVICE_ID_RAZER_FIREFLY_V2:
    case USB_DEVICE_ID_RAZER_MOUSE_BUNGEE_V3_CHROMA:
    case USB_DEVICE_ID_RAZER_BASE_STATION_V2_CHROMA:
    case USB_DEVICE_ID_RAZER_THUNDERBOLT_4_DOCK_CHROMA:
    case USB_DEVICE_ID_RAZER_CHARGING_PAD_CHROMA:
    case USB_DEVICE_ID_RAZER_RAPTOR_27:
    case USB_DEVICE_ID_RAZER_CHROMA_ADDRESSABLE_RGB_CONTROLLER:
        return 0;
    case USB_DEVICE_ID_RAZER_NOMMO_PRO:
    case USB_DEVICE_ID_RAZER_NOMMO_CHROMA:
    case USB_DEVICE_ID_RAZER_CORE_X_CHROMA:
    case USB_DEVICE_ID_RAZER_LAPTOP_STAND_CHROMA:
    case USB_DEVICE_ID_RAZER_LIANLI_O11_DYNAMIC:
    case USB_DEVICE_ID_RAZER_TOMAHAWK_ATX:
        return USB_INTERFACE_PROTOCOL_KEYBOARD;
    default:
        return USB_INTERFACE_PROTOCOL_MOUSE;
    }
}

static unsigned char expected_brightness(unsigned short pid)
{
    switch (pid) {
    case USB_DEVICE_ID_RAZER_FIREFLY_HYPERFLUX:
    case USB_DEVICE_ID_RAZER_FIREFLY_V2:
    case USB_DEVICE_ID_RAZER_FIREFLY_V2_PRO:
    case USB_DEVICE_ID_RAZER_GOLIATHUS_CHROMA:
    case USB_DEVICE_ID_RAZER_GOLIATHUS_CHROMA_EXTENDED:
    case USB_DEVICE_ID_RAZER_GOLIATHUS_CHROMA_3XL:
    case USB_DEVICE_ID_RAZER_STRIDER_CHROMA:
        return 255;
    default:
        return 0;
    }
}

static bool needs_mode(struct binding *b)
{
    unsigned short pid = usb_for(b)->descriptor.idProduct;
    return b->alt.desc.bInterfaceProtocol == expected_protocol(pid) &&
           pid != USB_DEVICE_ID_RAZER_KRAKEN_KITTY_EDITION &&
           pid != USB_DEVICE_ID_RAZER_CHARGING_PAD_CHROMA &&
           pid != USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO;
}

static void check_no_owned_attributes(struct binding *b)
{
    for (int i = 0; i < ATTR_COUNT; ++i) {
        if (b->present[i] != b->inherited[i])
            fprintf(stderr, "pid=%04x protocol=%d leaked %s\n", usb_for(b)->descriptor.idProduct,
                    b->alt.desc.bInterfaceProtocol, attr_names[i]);
        assert(b->present[i] == b->inherited[i]);
    }
}

static void check_callback_data(struct binding *b)
{
    struct razer_accessory_device *dev = hid_get_drvdata(&b->hdev);
    assert(dev && dev == b->private && dev->lock.initialized);
    assert(dev->hdev == &b->hdev && dev->usb_dev == usb_for(b));
    assert(dev->usb_vid == 0x1532 && dev->usb_pid == usb_for(b)->descriptor.idProduct);
    assert(dev->usb_interface_protocol == b->alt.desc.bInterfaceProtocol);
    assert(dev->saved_brightness == (b->alt.desc.bInterfaceProtocol == expected_protocol(dev->usb_pid)
                                    ? expected_brightness(dev->usb_pid) : 0));
    char output[128];
    assert(razer_attr_read_device_type(&b->hdev.dev, NULL, output) > 0);
    assert(strchr(output, '\n'));
    if (dev->dock_role == RAZER_DOCK_INTERFACE_CONTROL) {
        assert(dev->dock);
        ssize_t length = razer_attr_read_mouse_connected(&b->hdev.dev, NULL, output);
        assert(length == -EAGAIN || length == 2);
        length = razer_attr_read_mouse_reported_dpi(&b->hdev.dev, NULL, output);
        assert(length == -ENODATA || length > 0);
        length = razer_attr_read_mouse_dpi_observation(&b->hdev.dev, NULL, output);
        assert(length == -ENODATA || length > 0);
    }
    atomic_fetch_add(&b->reader_calls, 1);
}

static void hid_set_drvdata(struct hid_device *hdev, void *data)
{
    struct binding *b = hdev->dev.binding;
    if (!data) {
        check_no_owned_attributes(b);
        assert(!b->started);
    }
    dev_set_drvdata(&hdev->dev, data);
}

static void *fake_kzalloc(size_t size)
{
    struct binding *b = alloc_owner;
    ++b->alloc_calls;
    if (b->fail_alloc) return NULL;
    assert(!b->private);
    b->private = calloc(1, size);
    assert(b->private);
    return b->private;
}

static void kfree(void *data)
{
    if (!data) return;
    for (size_t i = 0; i < ARRAY_SIZE(bindings); ++i) {
        struct binding *b = bindings[i];
        if (b && b->private == data) {
            check_no_owned_attributes(b);
            assert(!b->started && !hid_get_drvdata(&b->hdev));
            assert(!b->opened && atomic_load(&b->hdev.dev.refs) == 1);
            assert(pthread_mutex_destroy(&((struct razer_accessory_device *)data)->lock.native) == 0);
            free(data);
            b->private = NULL;
            ++b->free_calls;
            return;
        }
    }
    struct razer_dock_state *state = data;
    assert(!registry_depth && !spin_depth && !state->control && !state->source && !state->snapshot.active);
    assert(!state->entry.next && !state->entry.prev && !state->work.pending && !state->work.running);
    assert(pthread_mutex_destroy(&state->lifecycle.native) == 0);
    assert(pthread_mutex_destroy(&state->notify_lock.native) == 0);
    assert(pthread_mutex_destroy(&state->lock.native) == 0);
    assert(pthread_mutex_destroy(&state->work.lock) == 0);
    assert(pthread_cond_destroy(&state->work.done) == 0);
    ++frees;
    free(data);
}

static void get_random_bytes(void *data, size_t size) { memset(data, 0x42, size); }

static int device_create_file(struct device *device, const struct device_attribute *attr)
{
    struct binding *b = device->binding;
    check_callback_data(b);  /* Visibility can immediately invoke a real reader. */
    if (++b->create_calls == b->fail_create) return b->create_error;
    assert(!b->present[attr->index]);
    b->present[attr->index] = true;
    b->created[b->created_count++] = attr->index;
    check_callback_data(b);
    return 0;
}

static void device_remove_file(struct device *device, const struct device_attribute *attr)
{
    struct binding *b = device->binding;
    check_callback_data(b);
    assert(b->present[attr->index] && !b->inherited[attr->index]);
    assert(b->created[b->created_count - 1 - b->removed_count] == attr->index);
    pthread_mutex_lock(&b->barrier);
    if (attr->index == dev_attr_device_type.index && b->read_active) {
        b->removing = true;
        pthread_cond_broadcast(&b->changed);
        while (b->read_active) pthread_cond_wait(&b->changed, &b->barrier);
    }
    pthread_mutex_unlock(&b->barrier);
    b->present[attr->index] = false;
    ++b->removed_count;
}

static int razer_set_device_mode(struct razer_accessory_device *device, int mode, int param)
{
    struct binding *b = device->hdev->dev.binding;
    check_callback_data(b);
    assert(needs_mode(b) && mode == 3 && param == 0);
    ++b->mode_calls;
    return b->mode_error;
}

static int hid_parse(struct hid_device *hdev)
{
    struct binding *b = hdev->dev.binding;
    check_callback_data(b);
    ++b->parse_calls;
    struct razer_accessory_device *dev = b->private;
    if (dev->dock) run_work(&dev->dock->work); /* Worker may run before parse/start completes. */
    return b->parse_error;
}

static int hid_hw_start(struct hid_device *hdev, int flags)
{
    struct binding *b = hdev->dev.binding;
    check_callback_data(b);
    assert(flags == HID_CONNECT_DEFAULT && b->parse_calls == 1);
    ++b->start_calls;
    if (b->start_error) return b->start_error;  /* HID core unwinds failed start. */
    u8 marker[16] = {4};
    assert(razer_raw_event(hdev, NULL, marker, sizeof(marker)) == 0); /* No input yet. */
    struct hid_input hi = { .input = &b->input };
    assert(razer_input_mapping(hdev, &hi, NULL, NULL, NULL, NULL) == 0);
    assert(razer_input_configured(hdev, &hi) == 0);
    b->started = true;
    return 0;
}

static void hid_hw_stop(struct hid_device *hdev)
{
    struct binding *b = hdev->dev.binding;
    check_no_owned_attributes(b);
    check_callback_data(b);
    assert(b->started);
    struct razer_accessory_device *dev = b->private;
    assert(!b->opened && !dev->dock_control_bound && !dev->dock_source_bound);
    pthread_mutex_lock(&b->barrier);
    b->stopping = true;
    pthread_cond_broadcast(&b->changed);
    while (b->raw_active) pthread_cond_wait(&b->changed, &b->barrier);
    pthread_mutex_unlock(&b->barrier);
    b->started = false;
    ++b->stop_calls;
}

static int hid_hw_open(struct hid_device *hdev)
{
    struct binding *b = hdev->dev.binding;
    struct razer_accessory_device *dev = b->private;
    assert(b->started && dev->dock_role == RAZER_DOCK_INTERFACE_NOTIFICATION);
    assert(dev->dock->source == hdev && dev->dock_source_bound);
    ++b->open_calls;
    if (b->open_error) return b->open_error;
    b->opened = true;
    return 0;
}

static void hid_hw_close(struct hid_device *hdev)
{
    struct binding *b = hdev->dev.binding;
    struct razer_accessory_device *dev = b->private;
    assert(b->started && b->opened && !dev->dock_source_bound && !dev->dock->source);
    b->opened = false;
    ++b->close_calls;
}

static void sysfs_notify(struct kobject *object, const char *directory, const char *name)
{
    struct binding *b = object->device->binding;
    assert(!spin_depth && !registry_depth && !raw_callback && !directory);
    int index = !strcmp(name, "mouse_connected") ? dev_attr_mouse_connected.index :
                !strcmp(name, "mouse_identity") ? dev_attr_mouse_identity.index :
                !strcmp(name, "mouse_dpi_observation") ? dev_attr_mouse_dpi_observation.index : dev_attr_mouse_reported_dpi.index;
    assert(!strcmp(name, "mouse_connected") || !strcmp(name, "mouse_reported_dpi") || !strcmp(name, "mouse_identity") || !strcmp(name, "mouse_dpi_observation"));
    assert(b->present[index]);
    check_callback_data(b);
    pthread_mutex_lock(&b->barrier);
    ++b->notify_calls;
    if (b->block_notify) {
        b->notify_active = true;
        pthread_cond_broadcast(&b->changed);
        while (!b->release_notify) pthread_cond_wait(&b->changed, &b->barrier);
    }
    pthread_mutex_unlock(&b->barrier);
}

static void usb_disable_autosuspend(struct usb_device *usb)
{
    assert(alloc_owner->started && usb == usb_for(alloc_owner));
    ++alloc_owner->suspend_calls;
}

static void input_report_key(struct input_dev *input, int key, int value)
{
    assert(input && key == KEY_PROG1 && (value == 0 || value == 1));
    struct binding *b = input->binding;
    check_callback_data(b);
    ++b->key_calls;
    if (b->block_raw && value == 1) {
        pthread_mutex_lock(&b->barrier);
        b->raw_active = true;
        pthread_cond_broadcast(&b->changed);
        while (!b->release_raw) pthread_cond_wait(&b->changed, &b->barrier);
        pthread_mutex_unlock(&b->barrier);
    }
}

static void input_sync(struct input_dev *input) { ++input->binding->sync_calls; }
"""

HARNESS = r"""
static void init_binding(struct binding *b, struct usb_device *usb, int protocol, int number)
{
    memset(b, 0, sizeof(*b));
    atomic_init(&b->reader_calls, 0);
    b->alt.desc.bInterfaceProtocol = protocol;
    b->alt.desc.bInterfaceNumber = number;
    b->intf.cur_altsetting = &b->alt;
    b->intf.usb = usb;
    b->intf.dev.parent = &usb->dev;
    b->hdev.bus = BUS_USB;
    b->hdev.dev.parent = &b->intf.dev;
    b->hdev.dev.binding = b;
    b->hdev.dev.kobj.device = &b->hdev.dev;
    atomic_init(&b->hdev.dev.refs, 1);
    if (!atomic_load(&usb->dev.refs)) atomic_init(&usb->dev.refs, 1);
    b->input.binding = b;
    assert(pthread_mutex_init(&b->barrier, NULL) == 0);
    assert(pthread_cond_init(&b->changed, NULL) == 0);
    for (size_t i = 0; i < ARRAY_SIZE(bindings); ++i) {
        if (!bindings[i]) { bindings[i] = b; return; }
    }
    assert(!"Too many fake bindings");
}

static int probe(struct binding *b)
{
    alloc_owner = b;
    fail_allocation = b->fail_shared;
    return razer_accessory_probe(&b->hdev, NULL);
}

static void finish(struct binding *b)
{
    check_no_owned_attributes(b);
    assert(!b->private && !hid_get_drvdata(&b->hdev) && !b->started);
    assert(b->removed_count == b->created_count);
    assert(b->free_calls == !b->fail_alloc);
    assert(b->open_calls == b->close_calls + !!b->open_error);
    assert(!b->opened && atomic_load(&b->hdev.dev.refs) == 1);
    u8 marker[16] = {4};
    assert(razer_raw_event(&b->hdev, NULL, marker, sizeof(marker)) == 0);
    for (size_t i = 0; i < ARRAY_SIZE(bindings); ++i)
        if (bindings[i] == b) bindings[i] = NULL;
    assert(pthread_mutex_destroy(&b->barrier) == 0);
    assert(pthread_cond_destroy(&b->changed) == 0);
}

static int run_case(unsigned short pid, int protocol, bool allocation_failure, int attribute_failure,
                    int attribute_error, int existing, int mode_failure, int parse_failure,
                    int start_failure, int expected, int *inventory)
{
    struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = pid } };
    struct binding b;
    init_binding(&b, &usb, protocol, 0);
    b.fail_alloc = allocation_failure;
    b.fail_create = attribute_failure;
    b.create_error = attribute_error;
    b.mode_error = mode_failure;
    b.parse_error = parse_failure;
    b.start_error = start_failure;
    if (existing >= 0) b.present[existing] = b.inherited[existing] = true;
    int result = probe(&b);
    if (result != expected) {
        fprintf(stderr, "pid=%04x protocol=%d alloc=%d attr=%d: got %d, expected %d\n",
                pid, protocol, allocation_failure, attribute_failure, result, expected);
        exit(EXIT_FAILURE);
    }
    if (!result) {
        check_callback_data(&b);
        assert(b.parse_calls == 1 && b.start_calls == 1 && b.stop_calls == 0 && b.suspend_calls == 1);
        assert(b.mode_calls == needs_mode(&b));
        assert((b.create_calls > 0) == (protocol == expected_protocol(pid)));
        assert(razer_accessory_match(&b.hdev, false));
        assert(razer_accessory_resume(&b.hdev) == 0);
        if (pid == USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO) {
            if (protocol == USB_INTERFACE_PROTOCOL_MOUSE) dock_attribute_count = b.created_count;
            b.alt.desc.bInterfaceNumber = 1;
            assert(!razer_accessory_match(&b.hdev, false));
            b.alt.desc.bInterfaceNumber = 0;
        }
        if (b.created_count > max_attributes) max_attributes = b.created_count;
        u8 unrelated[32] = {0};
        for (int size = -1; size <= 32; ++size)
            assert(razer_raw_event(&b.hdev, NULL, unrelated, size) == 0);
        assert(razer_raw_event(&b.hdev, NULL, NULL, 16) == 0);
        assert(b.key_calls == 0 && b.sync_calls == 0);
        u8 marker[16] = {4};
        assert(razer_raw_event(&b.hdev, NULL, marker, sizeof(marker)) == 1);
        assert(b.key_calls == 2 && b.sync_calls == 1);
        if (inventory) memcpy(inventory, b.created, sizeof(b.created));
#ifdef RAZER_ACCESSORY_MAX_ATTRIBUTES
        struct razer_accessory_device *dev = b.private;
        unsigned int count = dev->num_attributes;
        dev->num_attributes = ARRAY_SIZE(dev->attributes);
        int calls = b.create_calls;
        assert(razer_accessory_create_device_file(&b.hdev.dev, &dev_attr_version) == -E2BIG);
        assert(b.create_calls == calls);
        dev->num_attributes = count;
#endif
        razer_accessory_disconnect(&b.hdev);
        assert(b.stop_calls == 1);
        razer_accessory_disconnect(&b.hdev);  /* Cleared state cannot be freed again. */
        assert(b.stop_calls == 1);
    } else {
        assert(b.stop_calls == 0 && b.suspend_calls == 0);
        if (allocation_failure || attribute_failure)
            assert(b.mode_calls == 0 && b.parse_calls == 0 && b.start_calls == 0);
        else if (mode_failure)
            assert(b.mode_calls == 1 && b.parse_calls == 0 && b.start_calls == 0);
        else if (parse_failure)
            assert(b.parse_calls == 1 && b.start_calls == 0);
        else if (start_failure)
            assert(b.parse_calls == 1 && b.start_calls == 1);
    }
    finish(&b);
    ++cases;
    return b.create_calls;
}

static void *blocked_reader(void *data)
{
    struct binding *b = data;
    pthread_mutex_lock(&b->barrier);
    b->read_active = true;
    pthread_cond_broadcast(&b->changed);
    while (!b->release_read) pthread_cond_wait(&b->changed, &b->barrier);
    check_callback_data(b);
    b->read_active = false;
    pthread_cond_broadcast(&b->changed);
    pthread_mutex_unlock(&b->barrier);
    return NULL;
}

static void *blocked_raw(void *data)
{
    struct binding *b = data;
    u8 marker[16] = {4};
    assert(razer_raw_event(&b->hdev, NULL, marker, sizeof(marker)) == 1);
    pthread_mutex_lock(&b->barrier);
    b->raw_active = false;
    pthread_cond_broadcast(&b->changed);
    pthread_mutex_unlock(&b->barrier);
    return NULL;
}

static void *disconnect_thread(void *data)
{
    teardown_thread = true;
    razer_accessory_disconnect(&((struct binding *)data)->hdev);
    return NULL;
}

static void concurrent_disconnect(bool raw)
{
    struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO } };
    struct binding b;
    init_binding(&b, &usb, USB_INTERFACE_PROTOCOL_MOUSE, 0);
    assert(probe(&b) == 0);
    b.block_raw = raw;
    pthread_t reader, remover;
    assert(pthread_create(&reader, NULL, raw ? blocked_raw : blocked_reader, &b) == 0);
    pthread_mutex_lock(&b.barrier);
    while (!(raw ? b.raw_active : b.read_active)) pthread_cond_wait(&b.changed, &b.barrier);
    pthread_mutex_unlock(&b.barrier);
    assert(pthread_create(&remover, NULL, disconnect_thread, &b) == 0);
    pthread_mutex_lock(&b.barrier);
    while (!(raw ? b.stopping : b.removing)) pthread_cond_wait(&b.changed, &b.barrier);
    assert(b.private && hid_get_drvdata(&b.hdev) == b.private && b.started && b.free_calls == 0);
    if (raw) b.release_raw = true;
    else b.release_read = true;
    pthread_cond_broadcast(&b.changed);
    pthread_mutex_unlock(&b.barrier);
    assert(pthread_join(reader, NULL) == 0);
    assert(pthread_join(remover, NULL) == 0);
    if (raw) assert(b.key_calls == 2 && b.sync_calls == 1);
    finish(&b);
    ++cases;
}

static void independent_interfaces(bool separate_usb, bool reverse)
{
    unsigned short pid = separate_usb ? USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO : USB_DEVICE_ID_RAZER_CHROMA_MUG;
    struct usb_device first = { .descriptor = { .idVendor = 0x1532, .idProduct = pid } };
    struct usb_device second = first;
    struct binding a, b;
    init_binding(&a, &first, USB_INTERFACE_PROTOCOL_MOUSE, 0);
    init_binding(&b, separate_usb ? &second : &first, separate_usb ? USB_INTERFACE_PROTOCOL_MOUSE : USB_INTERFACE_PROTOCOL_KEYBOARD,
                 separate_usb ? 0 : 1);
    assert(razer_accessory_match(&a.hdev, false) && razer_accessory_match(&b.hdev, false));
    assert(probe(&a) == 0 && probe(&b) == 0);
    assert(a.private != b.private);
    assert(!first.dev.driver_data && !second.dev.driver_data); /* USB parent ownership is untouched. */
    struct binding *early = reverse ? &b : &a, *late = reverse ? &a : &b;
    razer_accessory_disconnect(&early->hdev);
    check_callback_data(late);
    assert(late->started && late->free_calls == 0);
    razer_accessory_disconnect(&late->hdev);
    finish(&a);
    finish(&b);
    ++cases;
}

static void init_dock(struct binding *b, struct usb_device *usb, int number)
{
    init_binding(b, usb, number ? 0 : USB_INTERFACE_PROTOCOL_MOUSE, number);
    if (number == 1) {
        b->endpoint.desc.bEndpointAddress = 0x82;
        b->endpoint.desc.bmAttributes = 3;
        b->alt.desc.bNumEndpoints = 1;
        b->alt.endpoint = &b->endpoint;
    }
    assert(razer_accessory_match(&b->hdev, false));
}

static struct razer_dock_state *dock_for(struct binding *b)
{
    return ((struct razer_accessory_device *)b->private)->dock;
}

static struct razer_dock_snapshot dock_snapshot(struct binding *b)
{
    struct razer_dock_snapshot result;
    razer_dock_state_snapshot(dock_for(b), &result);
    return result;
}

static void dock_link(struct binding *b, bool up)
{
    u8 data[16] = {5, 9, up ? 3 : 2};
    raw_callback = true;
    assert(razer_raw_event(&b->hdev, NULL, data, sizeof(data)) == 0);
    raw_callback = false;
}

static void dock_confirm(struct binding *control)
{
    struct razer_report inventory = { .data_size = 4, .arguments = {1, 1, 0, 0xe8} };
    struct razer_report serial = { .data_size = 22, .arguments = "AA123456" };
    struct razer_dock_snapshot result;
    /* Simulated already-validated identity observations, never a real query. */
    assert(razer_dock_state_confirm(dock_for(control), dock_snapshot(control).token,
                                   &inventory, &serial, &inventory, &result) == 0);
}

static void check_unknown(struct binding *control)
{
    char buf[128];
    assert(razer_attr_read_mouse_connected(&control->hdev.dev, NULL, buf) == -EAGAIN);
    assert(razer_attr_read_mouse_reported_dpi(&control->hdev.dev, NULL, buf) == -ENODATA);
    assert(!dock_snapshot(control).identity_valid && !dock_snapshot(control).dpi_valid);
}

static void dock_roles(void)
{
    struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
    for (int number = 0; number < 4; ++number)
        for (int protocol = 0; protocol < 3; ++protocol)
            for (int address = 0; address < 256; ++address)
                for (int attributes = 0; attributes < 4; ++attributes) {
                    struct binding b;
                    init_binding(&b, &usb, protocol, number);
                    b.alt.endpoint = &b.endpoint; b.alt.desc.bNumEndpoints = 1;
                    b.endpoint.desc = (struct usb_endpoint_descriptor){address, attributes};
                    bool notification = number == 1 && address == 0x82 && attributes == 3;
                    assert(razer_accessory_match(&b.hdev, false) == (number == 0 || notification));
                    enum razer_dock_interface role = razer_dock_interface_role(&b.hdev);
                    assert(role == (number == 0 && protocol == 2 ? RAZER_DOCK_INTERFACE_CONTROL :
                                    notification ? RAZER_DOCK_INTERFACE_NOTIFICATION : RAZER_DOCK_INTERFACE_NONE));
                    b.fail_alloc = true; /* No probe/private allocation in this descriptor-only case. */
                    finish(&b);
                }
    struct binding b; init_dock(&b, &usb, 1);
    for (int count = 0; count < 4; ++count) {
        b.alt.desc.bNumEndpoints = count;
        assert(razer_accessory_match(&b.hdev, false) == (count == 1));
    }
    b.alt.desc.bNumEndpoints = 1; b.alt.endpoint = NULL;
    assert(!razer_accessory_match(&b.hdev, false));
    b.fail_alloc = true; finish(&b);
    ++cases;
}

static void dock_attachment(void)
{
    for (int first = 0; first < 2; ++first) {
        for (int removed = 0; removed < 2; ++removed) {
            struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
            struct binding control, source;
            init_dock(&control, &usb, 0); init_dock(&source, &usb, 1);
            assert(probe(first ? &source : &control) == 0);
            assert(probe(first ? &control : &source) == 0);
            assert(dock_for(&control) == dock_for(&source));
            assert(control.create_calls == dock_attribute_count && source.create_calls == 0);
            assert(control.open_calls == 0 && source.open_calls == 1 && source.opened);
            assert(!control.mode_calls && !source.mode_calls && atomic_load(&usb.dev.refs) == 2);
            check_unknown(&control);
            /* Notifications update before an input target is configured; link
             * reports remain forwarded and cannot authorize an identity.
             */
            struct razer_accessory_device *src = source.private;
            struct input_dev *input = src->input; src->input = NULL;
            dock_link(&source, true); src->input = input;
            assert(dock_snapshot(&control).link == RAZER_DOCK_LINK_UP && !dock_snapshot(&control).identity_valid);
            char buf[128];
            assert(razer_attr_read_mouse_connected(&control.hdev.dev, NULL, buf) == 2 && !strcmp(buf, "1\n"));
            dock_link(&control, false); /* Control interface reports are not notification authority. */
            assert(dock_snapshot(&control).link == RAZER_DOCK_LINK_UP);
            u8 dpi[16] = {5, 2, 3, 0x20, 6, 0x40};
            assert(razer_raw_event(&source.hdev, NULL, dpi, sizeof(dpi)) == 0);
            assert(!dock_snapshot(&control).dpi_valid);
            dock_confirm(&control);
            assert(razer_raw_event(&source.hdev, NULL, dpi, sizeof(dpi)) == 0);
            assert(razer_attr_read_mouse_reported_dpi(&control.hdev.dev, NULL, buf) == 9 && !strcmp(buf, "800:1600\n"));
            struct razer_dock_snapshot sample = dock_snapshot(&control);
            char expected[128];
            snprintf(expected, sizeof(expected), "1:%llu:%llu:1:00e8:%s:1:800:1600\n",
                     (unsigned long long)sample.token.instance, (unsigned long long)sample.token.generation, sample.serial);
            assert(razer_attr_read_mouse_dpi_observation(&control.hdev.dev, NULL, buf) == (ssize_t)strlen(expected));
            assert(!strcmp(buf, expected));
            assert(razer_raw_event(&source.hdev, NULL, dpi, sizeof(dpi)) == 0);
            assert(dock_snapshot(&control).dpi_sequence == 2);
            run_work(&dock_for(&control)->work);
            assert(control.notify_calls >= 4 && !source.notify_calls);
            struct razer_dock_token old = dock_snapshot(&control).token;
            assert(razer_accessory_resume(&source.hdev) == 0);
            check_unknown(&control);
            assert(razer_dock_state_check(dock_for(&control), old) == -ESTALE);
            dock_link(&source, true); dock_confirm(&control);
            struct binding *early = removed ? &source : &control, *late = removed ? &control : &source;
            razer_accessory_disconnect(&early->hdev); finish(early);
            if (removed) check_unknown(&control);
            else { dock_link(&source, true); assert(!dock_snapshot(&source).active); }
            assert(atomic_load(&usb.dev.refs) == 2);
            razer_accessory_disconnect(&late->hdev); finish(late);
            assert(atomic_load(&usb.dev.refs) == 1);
            ++cases;
        }
    }
}

static void dock_failures(void)
{
    for (int number = 0; number < 2; ++number) {
        struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
        struct binding b; init_dock(&b, &usb, number); b.fail_shared = true;
        assert(probe(&b) == -ENOMEM && b.create_calls == 0 && b.start_calls == 0);
        finish(&b); assert(atomic_load(&usb.dev.refs) == 1);
        init_dock(&b, &usb, number); assert(probe(&b) == 0);
        razer_accessory_disconnect(&b.hdev); finish(&b);
        ++cases;
    }
    for (int error = 0; error < 4; ++error) {
        const int errors[] = {-EIO, -EACCES, -ENODEV, -ETIMEDOUT};
        struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
        struct binding control, source; init_dock(&control, &usb, 0); init_dock(&source, &usb, 1);
        assert(probe(&control) == 0); dock_confirm(&control);
        source.open_error = errors[error];
        assert(probe(&source) == errors[error]);
        assert(source.stop_calls == 1 && source.open_calls == 1 && source.close_calls == 0);
        finish(&source); check_unknown(&control);
        assert(!dock_for(&control)->source && atomic_load(&usb.dev.refs) == 2);
        razer_accessory_disconnect(&control.hdev); finish(&control);
        ++cases;
    }
    for (int role = 0; role < 2; ++role) {
        struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
        struct binding owner, duplicate; init_dock(&owner, &usb, role); init_dock(&duplicate, &usb, role);
        assert(probe(&owner) == 0);
        assert(probe(&duplicate) == -EBUSY);
        assert(duplicate.stop_calls == role && duplicate.open_calls == 0);
        finish(&duplicate);
        assert((role ? dock_for(&owner)->source : dock_for(&owner)->control) == &owner.hdev);
        assert(dock_for(&owner)->ref.count == 1);
        razer_accessory_disconnect(&owner.hdev); finish(&owner);
        ++cases;
    }
    for (int role = 0; role < 2; ++role) {
        for (int failure = 0; failure < 2; ++failure) {
            struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
            struct binding companion, failing;
            init_dock(&companion, &usb, !role); init_dock(&failing, &usb, role);
            assert(probe(&companion) == 0);
            if (failure) failing.start_error = -EIO;
            else failing.parse_error = -EPROTO;
            assert(probe(&failing) == (failure ? -EIO : -EPROTO));
            assert(failing.stop_calls == 0 && failing.open_calls == 0);
            finish(&failing);
            assert(companion.private && companion.started && dock_for(&companion)->ref.count == 1);
            razer_accessory_disconnect(&companion.hdev); finish(&companion);
            ++cases;
        }
        struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
        atomic_init(&usb.dev.refs, 1);
        struct razer_dock_state *state = razer_dock_state_get(&usb);
        assert(!IS_ERR(state));
        state->snapshot.token.generation = U64_MAX - 1; /* Quiescent saturation injection. */
        struct binding b; init_dock(&b, &usb, role);
        assert(probe(&b) == -EOVERFLOW && !state->source && !state->control);
        assert(b.stop_calls == role && b.open_calls == 0 && state->ref.count == 1);
        finish(&b); razer_dock_state_put(state);
        assert(atomic_load(&usb.dev.refs) == 1);
        ++cases;
    }
    /* Existing state acquisition cannot be an allocation failure; partial
     * publication removes only this failed controller's owned prefix.
     */
    for (int position = 1; position <= dock_attribute_count; ++position) {
        for (int inherited = 0; inherited < 2; ++inherited) {
            struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
            struct binding source, control; init_dock(&source, &usb, 1); init_dock(&control, &usb, 0);
            assert(probe(&source) == 0);
            int inventory[ATTR_COUNT];
            struct binding sample; init_dock(&sample, &usb, 0); assert(probe(&sample) == 0);
            memcpy(inventory, sample.created, sizeof(inventory));
            razer_accessory_disconnect(&sample.hdev); finish(&sample);
            control.fail_create = position; control.create_error = inherited ? -EEXIST : -ENOSPC;
            control.fail_shared = true;
            if (inherited) control.present[inventory[position - 1]] = control.inherited[inventory[position - 1]] = true;
            assert(probe(&control) == control.create_error);
            finish(&control);
            assert(dock_for(&source)->source == &source.hdev && dock_for(&source)->ref.count == 1);
            razer_accessory_disconnect(&source.hdev); finish(&source);
            ++cases;
        }
    }
}

static void dock_physical_isolation(void)
{
    struct usb_device a = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } }, b = a;
    struct binding ca, sa, cb, sb;
    init_dock(&ca, &a, 0); init_dock(&sa, &a, 1); init_dock(&cb, &b, 0); init_dock(&sb, &b, 1);
    assert(probe(&ca) == 0 && probe(&sa) == 0 && probe(&cb) == 0 && probe(&sb) == 0);
    assert(dock_for(&ca) == dock_for(&sa) && dock_for(&cb) == dock_for(&sb) && dock_for(&ca) != dock_for(&cb));
    assert(razer_dock_state_source_bind(dock_for(&cb), &sa.hdev) == -ENODEV);
    dock_link(&sa, true); check_unknown(&cb);
    assert(dock_snapshot(&ca).link == RAZER_DOCK_LINK_UP);
    razer_accessory_disconnect(&ca.hdev); finish(&ca);
    razer_accessory_disconnect(&sa.hdev); finish(&sa);
    dock_link(&sb, true);
    assert(dock_snapshot(&cb).link == RAZER_DOCK_LINK_UP && sb.opened);
    razer_accessory_disconnect(&sb.hdev); finish(&sb); check_unknown(&cb);
    razer_accessory_disconnect(&cb.hdev); finish(&cb);
    assert(atomic_load(&a.dev.refs) == 1 && atomic_load(&b.dev.refs) == 1);
    ++cases;
}

static void dock_blocked_worker(bool callback)
{
    struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
    struct binding control, source; init_dock(&control, &usb, 0); init_dock(&source, &usb, 1);
    assert(probe(&control) == 0 && probe(&source) == 0);
    dock_link(&source, true);
    struct razer_dock_state *state = dock_for(&control);
    control.block_notify = callback; pause_work = !callback;
    watched_mutex = callback ? &state->notify_lock : NULL;
    reached_mutex = work_paused = cancel_waiting = release_work = false;
    pthread_t worker, remover;
    assert(pthread_create(&worker, NULL, run_work, &state->work) == 0);
    if (callback) {
        pthread_mutex_lock(&control.barrier);
        while (!control.notify_active) pthread_cond_wait(&control.changed, &control.barrier);
        pthread_mutex_unlock(&control.barrier);
    } else {
        pthread_mutex_lock(&barrier);
        while (!work_paused) pthread_cond_wait(&changed, &barrier);
        pthread_mutex_unlock(&barrier);
    }
    assert(pthread_create(&remover, NULL, disconnect_thread, &control) == 0);
    pthread_mutex_lock(&barrier);
    while (!(callback ? reached_mutex : cancel_waiting)) pthread_cond_wait(&changed, &barrier);
    pthread_mutex_unlock(&barrier);
    assert(!dock_snapshot(&source).active && control.removed_count == 0 && control.free_calls == 0);
    assert(atomic_load(&usb.dev.refs) == 2);
    if (callback) {
        assert(atomic_load(&control.hdev.dev.refs) == 2);
        pthread_mutex_lock(&control.barrier);
        control.release_notify = true; pthread_cond_broadcast(&control.changed);
        pthread_mutex_unlock(&control.barrier);
    } else {
        pthread_mutex_lock(&barrier);
        release_work = true; pthread_cond_broadcast(&changed);
        pthread_mutex_unlock(&barrier);
    }
    assert(pthread_join(worker, NULL) == 0 && pthread_join(remover, NULL) == 0);
    finish(&control);
    watched_mutex = NULL; pause_work = false;
    razer_accessory_disconnect(&source.hdev); finish(&source);
    ++cases;
}

static struct binding *delayed_source;
static void pause_source_spin(spinlock_t *lock)
{
    struct binding *b = delayed_source;
    if (!raw_callback || !b || lock != &dock_for(b)->lock) return;
    pthread_mutex_lock(&b->barrier);
    b->raw_active = true; pthread_cond_broadcast(&b->changed);
    while (!b->release_raw) pthread_cond_wait(&b->changed, &b->barrier);
    pthread_mutex_unlock(&b->barrier);
}
static void *delayed_source_report(void *data)
{
    struct binding *b = data;
    dock_link(b, true);
    pthread_mutex_lock(&b->barrier);
    b->raw_active = false; pthread_cond_broadcast(&b->changed);
    pthread_mutex_unlock(&b->barrier);
    return NULL;
}
static void dock_blocked_source(void)
{
    struct usb_device usb = { .descriptor = { .idVendor = 0x1532, .idProduct = 0xa4 } };
    struct binding control, source; init_dock(&control, &usb, 0); init_dock(&source, &usb, 1);
    assert(probe(&control) == 0 && probe(&source) == 0);
    delayed_source = &source; before_spin = pause_source_spin;
    pthread_t reader, remover;
    assert(pthread_create(&reader, NULL, delayed_source_report, &source) == 0);
    pthread_mutex_lock(&source.barrier);
    while (!source.raw_active) pthread_cond_wait(&source.changed, &source.barrier);
    pthread_mutex_unlock(&source.barrier);
    assert(pthread_create(&remover, NULL, disconnect_thread, &source) == 0);
    pthread_mutex_lock(&source.barrier);
    while (!source.stopping) pthread_cond_wait(&source.changed, &source.barrier);
    assert(source.private && !source.opened && !dock_for(&source)->source && source.free_calls == 0);
    source.release_raw = true; pthread_cond_broadcast(&source.changed);
    pthread_mutex_unlock(&source.barrier);
    assert(pthread_join(reader, NULL) == 0 && pthread_join(remover, NULL) == 0);
    before_spin = NULL; delayed_source = NULL;
    finish(&source); check_unknown(&control);
    razer_accessory_disconnect(&control.hdev); finish(&control);
    ++cases;
}

int main(void)
{
    const struct rlimit no_core = {0, 0};
    assert(setrlimit(RLIMIT_CORE, &no_core) == 0);
    registry_mutex = &razer_dock_states_lock;
    const int errors[] = {-EACCES, -ENOSPC, -EEXIST};
    for (size_t p = 0; p < ARRAY_SIZE(pids); ++p) {
        for (int index = 0; index <= USB_INTERFACE_PROTOCOL_MOUSE; ++index) {
            int protocol = (expected_protocol(pids[p]) + index) % 3;
            int inventory[ATTR_COUNT];
            int count = run_case(pids[p], protocol, false, 0, 0, -1, 0, 0, 0, 0, inventory);
            for (int attr = 1; attr <= count; ++attr)
                for (size_t e = 0; e < ARRAY_SIZE(errors); ++e)
                    assert(run_case(pids[p], protocol, false, attr, errors[e],
                                    errors[e] == -EEXIST ? inventory[attr - 1] : -1,
                                    0, 0, 0, errors[e], NULL) == attr);
            run_case(pids[p], protocol, true, 0, 0, -1, 0, 0, 0, -ENOMEM, NULL);
            if (protocol == expected_protocol(pids[p]) && pids[p] != USB_DEVICE_ID_RAZER_KRAKEN_KITTY_EDITION &&
                pids[p] != USB_DEVICE_ID_RAZER_CHARGING_PAD_CHROMA && pids[p] != USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO)
                run_case(pids[p], protocol, false, 0, 0, -1, -ETIMEDOUT, 0, 0, -ETIMEDOUT, NULL);
            run_case(pids[p], protocol, false, 0, 0, -1, 0, -EPROTO, 0, -EPROTO, NULL);
            run_case(pids[p], protocol, false, 0, 0, -1, 0, 0, -EIO, -EIO, NULL);
        }
    }
    for (int raw = 0; raw <= 1; ++raw) concurrent_disconnect(raw);
    for (int separate = 0; separate <= 1; ++separate)
        for (int reverse = 0; reverse <= 1; ++reverse) independent_interfaces(separate, reverse);
    dock_roles(); dock_attachment(); dock_failures(); dock_physical_isolation();
    dock_blocked_worker(true); dock_blocked_worker(false); dock_blocked_source();
    printf("%d fake accessory probe/teardown cases passed (%zu PIDs including unknown; %d attributes; max %d/interface)\n",
           cases, ARRAY_SIZE(pids), ATTR_COUNT, max_attributes);
    assert(allocations == frees && cancel_calls > 0 && razer_dock_states.next == &razer_dock_states);
    return 0;
}
"""


class AccessoryProbeTest(unittest.TestCase):
    def run_harness(self, compiler_name):
        compiler = shutil.which(compiler_name)
        if compiler is None:
            self.skipTest(compiler_name + ' is required for accessory lifetime regressions')
        driver = Path(__file__).resolve().parents[2] / 'driver'
        source = (driver / 'razeraccessory_driver.c').read_text()
        header = (driver / 'razeraccessory_driver.h').read_text()
        common = (driver / 'razercommon.h').read_text()
        names = ['razer_attr_read_device_type', 'razer_accessory_init', 'razer_accessory_create_device_file',
                 'razer_accessory_remove_device_files', 'razer_setup_input', 'razer_input_configured',
                 'razer_input_mapping', 'razer_accessory_match', 'razer_raw_event',
                 'razer_accessory_probe', 'razer_accessory_disconnect', 'razer_accessory_cleanup',
                 'razer_attr_read_mouse_connected', 'razer_attr_read_mouse_reported_dpi', 'razer_attr_read_mouse_dpi_observation',
                 'razer_accessory_dock_notify', 'razer_accessory_resume']
        functions = {}
        for name in names:
            match = re.search(r'^static [^\n]+\b' + name + r'\([^\n]*\n\{.*?^\}', source, re.M | re.S)
            if match is not None:
                functions[name] = match.group()
        self.assertIn('razer_accessory_probe', functions)
        pids = re.findall(r'^#define (USB_DEVICE_ID_RAZER_\w+) (0x[0-9A-Fa-f]+)', header, re.M)
        definitions = '\n'.join('#define ' + name + ' ' + value for name, value in pids)
        definitions += '\n' + re.search(r'^#define USB_VENDOR_ID_RAZER[^\n]+', common, re.M).group()
        capacity = re.search(r'^#define RAZER_ACCESSORY_MAX_ATTRIBUTES[^\n]+', header, re.M)
        if capacity:
            definitions += '\n' + capacity.group()
        private = re.search(r'struct razer_accessory_device \{.*?^\};', header, re.M | re.S).group()
        attributes = sorted(set(re.findall(r'\bdev_attr_\w+', functions['razer_accessory_probe'])))
        definitions += f'\n#define ATTR_COUNT {len(attributes)}\n'
        definitions += '\n'.join(f'static const struct device_attribute {name} = {{ {i} }};' for i, name in enumerate(attributes))
        definitions += '\nstatic const char *attr_names[] = { ' + ', '.join(f'"{name}"' for name in attributes) + ' };\n'
        definitions += 'static const unsigned short pids[] = { ' + ', '.join(name for name, value in pids) + ', 0xffff };\n'
        prototypes = '\n'.join(function.split('\n{')[0] + ';' for function in functions.values())
        local_macro = re.search(r'^#define CREATE_DEVICE_FILE[^\n]*\n(?:[^\n]*\\\n)*[^\n]*', source, re.M)
        macro = local_macro or re.search(r'^#define CREATE_DEVICE_FILE[^\n]*\n(?:[^\n]*\\\n)*[^\n]*', common, re.M)
        self.assertIsNotNone(macro)
        types = common[common.index('union transaction_id_union'):common.index('struct razer_argb_report')]
        headers = '\n'.join(re.sub(r'^#include[^\n]+', '', (driver / name).read_text(), flags=re.M)
                            for name in ('razeraccessory_dock.h', 'razeraccessory_dock_state.h'))
        protocol = (driver / 'razeraccessory_dock.c').read_text()
        decoders = []
        for name in ('razer_dock_payload_size', 'razer_dock_decode_slots', 'razer_dock_decode_serial', 'razer_dock_decode_notification', 'razer_dock_decode_nearby'):
            match = re.search(r'^(?:static )?int ' + name + r'\([^\n]*\n\{.*?^\}', protocol, re.M | re.S)
            self.assertIsNotNone(match, name)
            decoders.append(match.group())
        state = re.sub(r'^#include[^\n]+', '', (driver / 'razeraccessory_dock_state.c').read_text(), flags=re.M)
        unit = '\n'.join([STUBS, definitions, types, headers, private, prototypes, *decoders, state,
                          FAKES, macro.group(), *functions.values(), HARNESS])
        with tempfile.TemporaryDirectory(prefix='openrazer-accessory-probe-') as temporary:
            executable = Path(temporary) / 'accessory-probe'
            result = subprocess.run([compiler, '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                                     '-Wno-unused-parameter', '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                                     '-pthread', '-x', 'c', '-', '-o', str(executable)],
                                    input=unit, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            result = subprocess.run([str(executable)], cwd=temporary, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertRegex(result.stdout, r'\d+ fake accessory probe/teardown cases passed')
            print(compiler_name + ': ' + result.stdout.strip())

    def test_probe_failure_unwind_with_gcc(self):
        self.run_harness('cc')

    def test_probe_failure_unwind_with_clang(self):
        self.run_harness('clang')
