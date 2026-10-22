// SPDX-License-Identifier: GPL-2.0-or-later
/* Naga V3 wire policy adapted from compat and immutable Swivelgames reference
 * 8b1b4099c5c2e5b1264001daa56f50c90c1bb154. No other mouse model fallback.
 */
#include <linux/errno.h>
#include <linux/kernel.h>
#include <linux/string.h>

#include "razercommon.h"
#include "razerchromacommon.h"
#include "razeraccessory_dock_settings.h"

static bool razer_dock_dpi_valid(u16 value)
{
    return value >= 100 && value <= 50000;
}

static int razer_dock_lighting_validate(const struct razer_dock_setting_value *value)
{
    unsigned int i, start, end;
    u16 zone, effect;

    if (value->count < 2)
        return -EINVAL;
    zone = value->items[0];
    effect = value->items[1];
    if (zone > 3 || effect > 9)
        return -EINVAL;
    if (zone == 3) {
        if (effect == 8)
            return value->count == 2 ? 0 : -EINVAL;
        if (effect != 9 || value->count < 7)
            return -EINVAL;
        start = value->items[2];
        end = value->items[3];
        if (start > end || end > 2 || value->count != 4 + 3 * (end - start + 1))
            return -EINVAL;
        for (i = 4; i < value->count; ++i)
            if (value->items[i] > 255)
                return -EINVAL;
        return 0;
    }
    switch (effect) {
    case 0: /* None */
    case 2: /* Spectrum */
    case 3: /* Random breathing */
        return value->count == 2 ? 0 : -EINVAL;
    case 1: /* Static */
    case 4: /* Single breathing */
        if (value->count != 5)
            return -EINVAL;
        break;
    case 5: /* Dual breathing */
        if (value->count != 8)
            return -EINVAL;
        break;
    case 6: /* Reactive: speed, RGB */
        if (value->count != 6 || value->items[2] < 1 || value->items[2] > 4)
            return -EINVAL;
        break;
    case 7: /* Wave is supported on logo/wheel only, not the thumb-grid API. */
        if (zone == 0)
            return -EOPNOTSUPP;
        return value->count == 3 && value->items[2] >= 1 && value->items[2] <= 2 ? 0 : -EINVAL;
    default:
        return -EINVAL;
    }
    for (i = effect == 6 ? 3 : 2; i < value->count; ++i)
        if (value->items[i] > 255)
            return -EINVAL;
    return 0;
}

int razer_dock_setting_validate(enum razer_dock_setting_kind kind, const struct razer_dock_setting_value *value)
{
    unsigned int i;

    if (!value || !value->count || value->count > ARRAY_SIZE(value->items))
        return -EINVAL;
    switch (kind) {
    case RAZER_DOCK_DPI:
        return value->count == 2 && razer_dock_dpi_valid(value->items[0]) && razer_dock_dpi_valid(value->items[1]) ? 0 : -EINVAL;
    case RAZER_DOCK_DPI_STAGES:
        if (value->count < 4 || value->items[1] < 1 || value->items[1] > RAZER_DOCK_MAX_DPI_STAGES ||
            value->items[0] < 1 || value->items[0] > value->items[1] || value->count != 2 + 2 * value->items[1])
            return -EINVAL;
        for (i = 2; i < value->count; ++i)
            if (!razer_dock_dpi_valid(value->items[i]))
                return -EINVAL;
        return 0;
    case RAZER_DOCK_SCROLL_MODE:
        return value->count == 1 && value->items[0] <= 2 ? 0 : -EINVAL;
    case RAZER_DOCK_SCROLL_ACCELERATION:
    case RAZER_DOCK_SCROLL_SMART_REEL:
        return value->count == 1 && value->items[0] <= 1 ? 0 : -EINVAL;
    case RAZER_DOCK_THUMB_BRIGHTNESS:
    case RAZER_DOCK_WHEEL_BRIGHTNESS:
    case RAZER_DOCK_LOGO_BRIGHTNESS:
        return value->count == 1 && value->items[0] <= 255 ? 0 : -EINVAL;
    case RAZER_DOCK_LIGHTING:
        return razer_dock_lighting_validate(value);
    default:
        return -EINVAL;
    }
}

static u8 razer_dock_brightness_led(enum razer_dock_setting_kind kind)
{
    return kind == RAZER_DOCK_THUMB_BRIGHTNESS ? ZERO_LED : kind == RAZER_DOCK_WHEEL_BRIGHTNESS ? SCROLL_WHEEL_LED : LOGO_LED;
}

static int razer_dock_setting_decode(enum razer_dock_setting_kind kind, const struct razer_report *response, struct razer_dock_setting_value *value)
{
    struct razer_dock_setting_value decoded = {0};
    unsigned int i, offset, minimum;

    if (response->data_size > sizeof(response->arguments))
        return -EMSGSIZE;
    minimum = kind == RAZER_DOCK_DPI ? 5 : kind == RAZER_DOCK_DPI_STAGES || kind >= RAZER_DOCK_THUMB_BRIGHTNESS ? 3 : 2;
    if (response->data_size < minimum)
        return -EMSGSIZE;
    if (response->arguments[0] != VARSTORE)
        return -EPROTO;
    if (kind == RAZER_DOCK_DPI) {
        decoded.count = 2;
        decoded.items[0] = ((u16)response->arguments[1] << 8) | response->arguments[2];
        decoded.items[1] = ((u16)response->arguments[3] << 8) | response->arguments[4];
    } else if (kind == RAZER_DOCK_DPI_STAGES) {
        unsigned int count = response->arguments[2];

        if (!count || count > RAZER_DOCK_MAX_DPI_STAGES || response->data_size < 3 + 7 * count)
            return -EMSGSIZE;
        decoded.count = 2 + 2 * count;
        decoded.items[0] = response->arguments[1];
        decoded.items[1] = count;
        for (i = 0; i < count; ++i) {
            offset = 3 + 7 * i;
            if (response->arguments[offset] != i)
                return -EPROTO;
            decoded.items[2 + 2 * i] = ((u16)response->arguments[offset + 1] << 8) | response->arguments[offset + 2];
            decoded.items[3 + 2 * i] = ((u16)response->arguments[offset + 3] << 8) | response->arguments[offset + 4];
        }
    } else {
        decoded.count = 1;
        if (kind >= RAZER_DOCK_THUMB_BRIGHTNESS) {
            if (response->arguments[1] != razer_dock_brightness_led(kind))
                return -EPROTO;
            decoded.items[0] = response->arguments[2];
        } else {
            decoded.items[0] = response->arguments[1];
        }
    }
    if (razer_dock_setting_validate(kind, &decoded))
        return -ERANGE;
    *value = decoded;
    return 0;
}

int razer_dock_setting_get_locked(struct hid_device *hdev, const struct razer_dock_guard *guard, enum razer_dock_setting_kind kind, struct razer_dock_setting_value *value)
{
    struct razer_report request, response;
    int err;

    if (!value || !guard || !guard->check)
        return -EINVAL;
    switch (kind) {
    case RAZER_DOCK_DPI:
        request = razer_chroma_misc_get_dpi_xy(VARSTORE);
        break;
    case RAZER_DOCK_DPI_STAGES:
        request = razer_chroma_misc_get_dpi_stages(VARSTORE);
        break;
    case RAZER_DOCK_SCROLL_MODE:
        request = razer_chroma_misc_get_scroll_mode_v2();
        break;
    case RAZER_DOCK_SCROLL_ACCELERATION:
        request = razer_chroma_misc_get_scroll_acceleration();
        break;
    case RAZER_DOCK_SCROLL_SMART_REEL:
        request = razer_chroma_misc_get_scroll_smart_reel();
        break;
    case RAZER_DOCK_THUMB_BRIGHTNESS:
    case RAZER_DOCK_WHEEL_BRIGHTNESS:
    case RAZER_DOCK_LOGO_BRIGHTNESS:
        request = razer_chroma_extended_matrix_get_brightness(VARSTORE, razer_dock_brightness_led(kind));
        break;
    case RAZER_DOCK_LIGHTING:
        return -EOPNOTSUPP;
    default:
        return -EINVAL;
    }
    err = razer_dock_exchange_locked(hdev, RAZER_DOCK_MOUSE, &request, &response, 0, NULL, guard);
    return err ? err : razer_dock_setting_decode(kind, &response, value);
}

static struct razer_rgb razer_dock_rgb(const u16 *items)
{
    struct razer_rgb rgb = {items[0], items[1], items[2]};

    return rgb;
}

static int razer_dock_lighting_set(struct hid_device *hdev, const struct razer_dock_guard *guard, const struct razer_dock_setting_value *value)
{
    struct razer_report request, response;
    struct razer_rgb a, b;
    u8 rgb[9], led;
    unsigned int i, zone = value->items[0], effect = value->items[1];
    int err;

    led = zone == 0 ? ZERO_LED : zone == 1 ? SCROLL_WHEEL_LED : LOGO_LED;
    if (zone == 3) {
        if (effect == 8) {
            request = razer_chroma_extended_matrix_effect_custom_frame();
        } else {
            for (i = 4; i < value->count; ++i)
                rgb[i - 4] = value->items[i];
            request = razer_chroma_extended_matrix_set_custom_frame2(0, value->items[2], value->items[3], rgb, 0);
        }
    } else {
        if (zone == 0 && (effect == 3 || effect == 4 || effect == 5 || effect == 6))
            led = BACKLIGHT_LED;
        switch (effect) {
        case 0:
            request = razer_chroma_extended_matrix_effect_none(VARSTORE, led);
            break;
        case 1:
            a = razer_dock_rgb(&value->items[2]);
            if (zone == 0) {
                request = get_razer_report(0x0f, 0x02, 0x06);
                request.arguments[2] = 0x08;
                err = razer_dock_exchange_locked(hdev, RAZER_DOCK_MOUSE, &request, &response, 0, NULL, guard);
                if (err)
                    return err;
                request = razer_naga_trinity_effect_static(&a);
            } else {
                request = razer_chroma_extended_matrix_effect_static(VARSTORE, led, &a);
            }
            break;
        case 2:
            request = razer_chroma_extended_matrix_effect_spectrum(VARSTORE, led);
            break;
        case 3:
            request = razer_chroma_extended_matrix_effect_breathing_random(VARSTORE, led);
            break;
        case 4:
            a = razer_dock_rgb(&value->items[2]);
            request = razer_chroma_extended_matrix_effect_breathing_single(VARSTORE, led, &a);
            break;
        case 5:
            a = razer_dock_rgb(&value->items[2]);
            b = razer_dock_rgb(&value->items[5]);
            request = razer_chroma_extended_matrix_effect_breathing_dual(VARSTORE, led, &a, &b);
            break;
        case 6:
            a = razer_dock_rgb(&value->items[3]);
            request = razer_chroma_extended_matrix_effect_reactive(VARSTORE, led, value->items[2], &a);
            break;
        default:
            request = razer_chroma_extended_matrix_effect_wave(VARSTORE, led, value->items[2]);
            break;
        }
    }
    return razer_dock_exchange_locked(hdev, RAZER_DOCK_MOUSE, &request, &response, 0, NULL, guard);
}

int razer_dock_setting_set_locked(struct hid_device *hdev, const struct razer_dock_guard *guard, enum razer_dock_setting_kind kind, const struct razer_dock_setting_value *value)
{
    struct razer_report request, response;
    struct razer_dock_setting_value observed;
    int err = razer_dock_setting_validate(kind, value);

    if (!guard || !guard->check)
        return -EINVAL;
    if (err)
        return err;
    if (kind == RAZER_DOCK_LIGHTING)
        return razer_dock_lighting_set(hdev, guard, value);
    switch (kind) {
    case RAZER_DOCK_DPI:
        request = razer_chroma_misc_set_dpi_xy(VARSTORE, value->items[0], value->items[1]);
        break;
    case RAZER_DOCK_DPI_STAGES:
        request = razer_chroma_misc_set_dpi_stages(VARSTORE, value->items[1], value->items[0], &value->items[2]);
        break;
    case RAZER_DOCK_SCROLL_MODE:
        request = razer_chroma_misc_set_scroll_mode_v2(value->items[0]);
        break;
    case RAZER_DOCK_SCROLL_ACCELERATION:
        request = razer_chroma_misc_set_scroll_acceleration(value->items[0]);
        break;
    case RAZER_DOCK_SCROLL_SMART_REEL:
        request = razer_chroma_misc_set_scroll_smart_reel_naga_v3_pro(value->items[0]);
        break;
    default:
        request = razer_chroma_extended_matrix_brightness(VARSTORE, razer_dock_brightness_led(kind), value->items[0]);
        break;
    }
    err = razer_dock_exchange_locked(hdev, RAZER_DOCK_MOUSE, &request, &response, 0, NULL, guard);
    if (!err)
        err = razer_dock_setting_get_locked(hdev, guard, kind, &observed);
    if (err)
        return err;
    if (observed.count != value->count || memcmp(observed.items, value->items, value->count * sizeof(value->items[0])))
        return -EIO;
    return 0;
}
