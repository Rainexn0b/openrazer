// SPDX-License-Identifier: GPL-2.0-or-later
/* Explicit guarded initial pairing files. No automatic command or background I/O.
 * Attribute lifetime/removal belongs to the existing per-interface probe ledger.
 */

#include <linux/device.h>
#include <linux/errno.h>
#include <linux/hid.h>
#include <linux/mutex.h>
#include <linux/timekeeping.h>

#include "razeraccessory_driver.h"
#include "razeraccessory_dock_pairing.h"

static int razer_pairing_ready(struct razer_accessory_device *device)
{
    if (!device || !device->dock || device->dock_role != RAZER_DOCK_INTERFACE_CONTROL)
        return -ENODEV;
    return READ_ONCE(device->dock_ready) ? 0 : -EAGAIN;
}

static ssize_t razer_pairing_read(struct device *dev, struct device_attribute *attr, char *buf)
{
    struct razer_accessory_device *device = dev_get_drvdata(dev);
    struct razer_dock_pairing_snapshot pairing;
    struct razer_dock_snapshot identity;
    unsigned int i, count;
    ssize_t length;
    bool verified;
    int err = razer_pairing_ready(device);

    if (err)
        return err;
    razer_dock_state_pairing_status(device->dock, ktime_get_boottime_ns() / 1000000, &pairing, &identity);
    if (!pairing.token.instance || !pairing.token.generation || pairing.token.generation == U64_MAX)
        return -EOVERFLOW;
    count = pairing.phase == RAZER_DOCK_PAIR_RESULTS ? pairing.nearby.count : 0;
    verified = pairing.phase == RAZER_DOCK_PAIR_VERIFIED;
    length = sysfs_emit(buf, "1:%llu:%llu:%u:%u",
                        (unsigned long long)pairing.token.instance,
                        (unsigned long long)pairing.token.generation, pairing.phase, count);
    for (i = 0; i < count; ++i)
        length += sysfs_emit_at(buf, length, ":%04x", pairing.nearby.pids[i]);
    length += sysfs_emit_at(buf, length, ":%llu:%s\n",
                            (unsigned long long)(verified ? identity.token.generation : 0),
                            verified ? identity.serial : "-");
    return length;
}

static ssize_t razer_pairing_write(struct device *dev, struct device_attribute *attr, const char *buf, size_t count)
{
    struct razer_accessory_device *device = dev_get_drvdata(dev);
    struct razer_dock_token token, started;
    struct razer_dock_snapshot identity;
    bool empty;
    int err;

    if (attr != &dev_attr_pairing_scan && attr != &dev_attr_pairing_select && attr != &dev_attr_pairing_reconcile)
        return -EINVAL;
    err = razer_dock_parse_pairing_request(buf, count, attr == &dev_attr_pairing_select, &token);
    if (!err)
        err = razer_pairing_ready(device);
    if (err)
        return err;
    if (attr == &dev_attr_pairing_scan)
        err = razer_dock_pairing_scan(device->hdev, &device->lock, device->dock, token, &started);
    else if (attr == &dev_attr_pairing_select)
        err = razer_dock_pairing_select(device->hdev, &device->lock, device->dock, token, true, &identity);
    else
        err = razer_dock_pairing_reconcile(device->hdev, &device->lock, device->dock, token, &empty, &identity);
    if (err)
        return err;
    return count;
}

DEVICE_ATTR(pairing_state, 0440, razer_pairing_read, NULL);
DEVICE_ATTR(pairing_scan, 0220, NULL, razer_pairing_write);
DEVICE_ATTR(pairing_select, 0220, NULL, razer_pairing_write);
DEVICE_ATTR(pairing_reconcile, 0220, NULL, razer_pairing_write);
