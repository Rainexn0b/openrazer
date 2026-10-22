/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef RAZERACCESSORY_DOCK_SETTINGS_H
#define RAZERACCESSORY_DOCK_SETTINGS_H

#include "razeraccessory_dock.h"

#define RAZER_DOCK_MAX_DPI_STAGES 5
#define RAZER_DOCK_SETTING_VALUES 16

enum razer_dock_setting_kind {
    RAZER_DOCK_DPI,
    RAZER_DOCK_DPI_STAGES,
    RAZER_DOCK_SCROLL_MODE,
    RAZER_DOCK_SCROLL_ACCELERATION,
    RAZER_DOCK_SCROLL_SMART_REEL,
    RAZER_DOCK_THUMB_BRIGHTNESS,
    RAZER_DOCK_WHEEL_BRIGHTNESS,
    RAZER_DOCK_LOGO_BRIGHTNESS,
    RAZER_DOCK_LIGHTING,
};

struct razer_dock_setting_value {
    u8 count;
    u16 items[RAZER_DOCK_SETTING_VALUES];
};

/* Only recognized slot-1 Naga sessions may call these protocol operations.
 * Caller holds the physical command mutex and supplies its per-exchange guard.
 * Scalar/DPI/stages writes require exact readback. Lighting is write-only:
 * success means validated command ACKs, not verified visual/effect state.
 */
int razer_dock_setting_validate(enum razer_dock_setting_kind kind, const struct razer_dock_setting_value *value);
int razer_dock_setting_get_locked(struct hid_device *hdev, const struct razer_dock_guard *guard, enum razer_dock_setting_kind kind, struct razer_dock_setting_value *value);
int razer_dock_setting_set_locked(struct hid_device *hdev, const struct razer_dock_guard *guard, enum razer_dock_setting_kind kind, const struct razer_dock_setting_value *value);

#endif
