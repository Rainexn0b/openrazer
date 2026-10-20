# SPDX-License-Identifier: GPL-2.0-or-later

"""Compile real accessory lifetime code with fake HID/sysfs, never device I/O."""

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
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/types.h>

#define USB_INTERFACE_PROTOCOL_KEYBOARD 1
#define USB_INTERFACE_PROTOCOL_MOUSE 2
#define HID_CONNECT_DEFAULT 0
#define EV_KEY 1
#define KEY_PROG1 148
#define hid_err(...) ((void)0)
#define hid_info(...) ((void)0)
#define mutex_init(lock) ((lock)->initialized = 1)
#define kzalloc_obj(value) fake_kzalloc(sizeof(value))
#define to_usb_interface(dev) ((struct usb_interface *)(dev))
#define interface_to_usbdev(intf) ((intf)->usb)
#define ARRAY_SIZE(array) (sizeof(array) / sizeof((array)[0]))
#define sysfs_emit(buf, ...) snprintf(buf, 128, __VA_ARGS__)
#define __set_bit(bit, array) ((array)[(bit) / 64] |= 1UL << ((bit) % 64))
typedef unsigned char u8;
struct binding;
struct mutex { int initialized; };
struct device { struct device *parent; void *driver_data; struct binding *binding; };
struct hid_device { struct device dev; };
struct hid_device_id { int unused; };
struct hid_report { int unused; };
struct hid_field { int unused; };
struct hid_usage { int unused; };
struct input_dev { unsigned long evbit[1], keybit[3]; struct binding *binding; };
struct hid_input { struct input_dev *input; };
struct usb_device { struct device dev; struct { unsigned short idVendor, idProduct; } descriptor; };
struct usb_host_interface { struct { int bInterfaceProtocol, bInterfaceNumber; } desc; };
struct usb_interface { struct device dev; struct usb_host_interface *cur_altsetting; struct usb_device *usb; };
struct device_attribute { int index; };
"""

FAKES = r"""
struct binding {
    struct hid_device hdev;
    struct usb_host_interface alt;
    struct usb_interface intf;
    struct input_dev input;
    void *private;
    bool present[ATTR_COUNT], inherited[ATTR_COUNT], started, fail_alloc;
    int created[ATTR_COUNT], created_count, removed_count;
    int alloc_calls, free_calls, create_calls, mode_calls, parse_calls, start_calls, stop_calls, suspend_calls;
    int fail_create, create_error, mode_error, parse_error, start_error, key_calls, sync_calls;
    atomic_int reader_calls;
    pthread_mutex_t barrier;
    pthread_cond_t changed;
    bool read_active, release_read, removing, block_raw, raw_active, release_raw, stopping;
};
static struct binding *bindings[8];
static _Thread_local struct binding *alloc_owner;
static int cases, max_attributes;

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
            free(data);
            b->private = NULL;
            ++b->free_calls;
            return;
        }
    }
    assert(!"Freeing unowned or already freed private state");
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
    pthread_mutex_lock(&b->barrier);
    b->stopping = true;
    pthread_cond_broadcast(&b->changed);
    while (b->raw_active) pthread_cond_wait(&b->changed, &b->barrier);
    pthread_mutex_unlock(&b->barrier);
    b->started = false;
    ++b->stop_calls;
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
    b->hdev.dev.parent = &b->intf.dev;
    b->hdev.dev.binding = b;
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
    return razer_accessory_probe(&b->hdev, NULL);
}

static void finish(struct binding *b)
{
    check_no_owned_attributes(b);
    assert(!b->private && !hid_get_drvdata(&b->hdev) && !b->started);
    assert(b->removed_count == b->created_count);
    assert(b->free_calls == !b->fail_alloc);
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
        if (pid == USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO) {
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

int main(void)
{
    const struct rlimit no_core = {0, 0};
    assert(setrlimit(RLIMIT_CORE, &no_core) == 0);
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
    printf("%d fake accessory probe/teardown cases passed (%zu PIDs including unknown; %d attributes; max %d/interface)\n",
           cases, ARRAY_SIZE(pids), ATTR_COUNT, max_attributes);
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
                 'razer_accessory_probe', 'razer_accessory_disconnect']
        functions = {}
        for name in names:
            match = re.search(r'^static [^\n]+\b' + name + r'\([^\n]*\n\{.*?^\}', source, re.M | re.S)
            if match is not None:
                functions[name] = match.group()
        self.assertIn('razer_accessory_probe', functions)
        pids = re.findall(r'^#define (USB_DEVICE_ID_RAZER_\w+) (0x[0-9A-Fa-f]+)', header, re.M)
        definitions = '\n'.join('#define ' + name + ' ' + value for name, value in pids)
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
        unit = '\n'.join([STUBS, definitions, private, prototypes, FAKES, macro.group(), *functions.values(), HARNESS])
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
