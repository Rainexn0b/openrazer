// SPDX-License-Identifier: GPL-2.0-or-later
/* Pairing wire values: Dennis/karaktaka, OpenRazer PR #2817 at
 * 35696749a372c96693885ae95de21357fcbc905d, building on mekwall's dock work.
 * Local adaptation: strict bounds, empty-dock preconditions, guarded one-shot
 * exchanges. Public captures are Basilisk evidence, NOT Naga V3 validation.
 * Do not copy the blocking first-nearby convenience flow or 00/b9 success test.
 */

#include <linux/errno.h>
#include <linux/kernel.h>
#include <linux/string.h>

#include "razercommon.h"
#include "razerchromacommon.h"
#include "razeraccessory_dock_pairing.h"

static int razer_dock_pairing_number(const char *text, u64 *number)
{
    u64 value = 0;

    if (!text[0] || text[0] == '0')
        return -EINVAL;
    while (*text) {
        unsigned int digit = (unsigned char)*text++ - '0';

        if (digit > 9)
            return -EINVAL;
        if (value > (U64_MAX - digit) / 10)
            return -ERANGE;
        value = value * 10 + digit;
    }
    *number = value;
    return 0;
}

int razer_dock_parse_pairing_request(const char *buf, size_t count, bool select, struct razer_dock_token *token)
{
    char text[96], *cursor = text, *fields[5];
    struct razer_dock_token parsed;
    size_t i, wanted = select ? 5 : 3;
    int err;

    if (!buf || !token || !count || count >= sizeof(text) || memchr(buf, '\0', count))
        return -EINVAL;
    memcpy(text, buf, count);
    if (text[count - 1] == '\n')
        --count;
    text[count] = '\0';
    for (i = 0; i < wanted; ++i) {
        fields[i] = strsep(&cursor, ":");
        if (!fields[i])
            return -EINVAL;
    }
    if (cursor || strcmp(fields[0], "1") || (select && (strcmp(fields[3], "00e8") || strcmp(fields[4], "isolated"))))
        return -EINVAL;
    err = razer_dock_pairing_number(fields[1], &parsed.instance);
    if (!err)
        err = razer_dock_pairing_number(fields[2], &parsed.generation);
    if (!err)
        *token = parsed;
    return err;
}

int razer_dock_pairing_empty(const struct razer_dock_slots *slots)
{
    size_t i;

    if (!slots || !slots->count || slots->count > RAZER_DOCK_MAX_SLOTS)
        return -EPROTO;
    for (i = 0; i < slots->count; ++i) {
        if (slots->slots[i].available || slots->slots[i].pid != 0xffff)
            return -EBUSY; /* Stored/offline is occupied too; never auto-unpair. */
    }
    return 0;
}

static int razer_dock_pairing_check_empty(struct hid_device *hdev, const struct razer_dock_guard *guard)
{
    struct razer_report request = get_razer_report(0, 0xbf, 0x1f), response;
    struct razer_dock_slots slots;
    int err;

    if (!guard || !guard->check)
        return -EINVAL;
    err = razer_dock_exchange_locked(hdev, RAZER_DOCK_STATUS, &request, &response, 1, NULL, guard);
    if (!err)
        err = razer_dock_decode_slots(&response, &slots);
    return err ? err : razer_dock_pairing_empty(&slots);
}

int razer_dock_pairing_scan_locked(struct hid_device *hdev, const struct razer_dock_guard *guard)
{
    struct razer_report request, response;
    int err = razer_dock_pairing_check_empty(hdev, guard);

    if (err)
        return err;
    request = razer_chroma_misc_set_hyperpolling_wireless_dongle_pair_step1(0);
    return razer_dock_exchange_locked(hdev, RAZER_DOCK_STATUS, &request, &response, 1, NULL, guard);
}

int razer_dock_pairing_select_locked(struct hid_device *hdev, const struct razer_dock_guard *guard, const struct razer_dock_nearby *nearby, bool isolated)
{
    struct razer_report request, response;
    size_t i;
    int err;

    if (!isolated || !nearby || !nearby->complete || nearby->count != 1 || nearby->pids[0] != 0x00e8)
        return -EINVAL;
    for (i = 1; i < ARRAY_SIZE(nearby->pids); ++i)
        if (nearby->pids[i])
            return -EINVAL;
    err = razer_dock_pairing_check_empty(hdev, guard);
    if (err)
        return err;
    /* Discovery already completed. Captures show 00/41 here, not a new scan. */
    request = razer_chroma_misc_set_hyperpolling_wireless_dongle_pair_step2(0x00e8);
    return razer_dock_exchange_locked(hdev, RAZER_DOCK_MOUSE, &request, &response, 3, NULL, guard);
}
