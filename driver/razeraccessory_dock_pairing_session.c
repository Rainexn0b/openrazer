// SPDX-License-Identifier: GPL-2.0-or-later
/* Explicit initial-only pairing sessions. No probe, timer or automatic caller. */

#include <linux/delay.h>
#include <linux/errno.h>
#include <linux/mutex.h>
#include <linux/timekeeping.h>

#include "razercommon.h"
#include "razeraccessory_dock_pairing.h"
#include "razeraccessory_dock_session.h"

struct razer_dock_pairing_call {
    struct hid_device *hdev;
    struct razer_dock_state *state;
    struct razer_dock_token token;
};

static u64 razer_dock_pairing_clock(void)
{
    return ktime_get_boottime_ns() / 1000000;
}

static int razer_dock_pairing_guard(void *context)
{
    struct razer_dock_pairing_call *call = context;

    return razer_dock_state_pairing_check(call->state, call->hdev, call->token, razer_dock_pairing_clock());
}

static int razer_dock_pairing_failure(struct razer_dock_pairing_call *call, int err)
{
    /* Stale failure cannot clear another scan's state. No query or rollback. */
    razer_dock_state_pairing_phase(call->state, call->hdev, call->token, razer_dock_pairing_clock(), RAZER_DOCK_PAIR_UNCERTAIN);
    return err;
}

int razer_dock_pairing_scan(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_token expected, struct razer_dock_token *started)
{
    struct razer_dock_pairing_call call = {hdev, state, expected};
    struct razer_dock_guard guard = {razer_dock_pairing_guard, &call};
    int err;

    if (!hdev || !lock || !state || !started)
        return -EINVAL;
    mutex_lock(lock);
    err = razer_dock_state_pairing_begin(state, hdev, expected, razer_dock_pairing_clock(), &call.token);
    if (!err) {
        err = razer_dock_pairing_scan_locked(hdev, &guard);
        if (err)
            razer_dock_pairing_failure(&call, err);
        else
            *started = call.token;
    }
    mutex_unlock(lock);
    return err;
}

static int razer_dock_pairing_inventory(struct razer_dock_pairing_call *call, struct razer_dock_slots *slots)
{
    struct razer_report request = get_razer_report(0, 0xbf, 31), response;
    struct razer_dock_guard guard = {razer_dock_pairing_guard, call};
    int err;

    err = razer_dock_exchange_locked(call->hdev, RAZER_DOCK_STATUS, &request, &response, 1, NULL, &guard);
    return err ? err : razer_dock_decode_slots(&response, slots);
}

static int razer_dock_pairing_verify(struct razer_dock_pairing_call *call, struct razer_dock_snapshot *identity)
{
    struct razer_dock_guard guard = {razer_dock_pairing_guard, call};
    struct razer_dock_slots slots;
    struct razer_dock_snapshot verified;
    size_t i;
    int err;

    err = razer_dock_session_pairing_identity_locked(call->hdev, call->state, call->token, razer_dock_pairing_clock(), &guard, &verified);
    if (!err)
        err = razer_dock_pairing_inventory(call, &slots);
    if (err)
        return err;
    if (!slots.count || !slots.slots[0].available || slots.slots[0].pid != 0xe8)
        return -ESTALE;
    for (i = 1; i < slots.count; ++i)
        if (slots.slots[i].available || slots.slots[i].pid != 0xffff)
            return -EBUSY;
    err = razer_dock_state_pairing_phase(call->state, call->hdev, call->token, razer_dock_pairing_clock(), RAZER_DOCK_PAIR_VERIFIED);
    if (!err)
        *identity = verified;
    return err;
}

int razer_dock_pairing_select(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_token token, bool isolated, struct razer_dock_snapshot *identity)
{
    struct razer_dock_pairing_call call = {hdev, state, token};
    struct razer_dock_guard guard = {razer_dock_pairing_guard, &call};
    struct razer_dock_pairing_snapshot pairing;
    struct razer_dock_snapshot verified;
    bool complete = false;
    unsigned int attempt;
    int err;

    if (!hdev || !lock || !state || !identity || !isolated)
        return -EINVAL;
    mutex_lock(lock);
    err = razer_dock_state_pairing_phase(state, hdev, token, razer_dock_pairing_clock(), RAZER_DOCK_PAIR_SELECTING);
    if (err)
        goto out;
    razer_dock_state_pairing_snapshot(state, razer_dock_pairing_clock(), &pairing);
    err = razer_dock_pairing_select_locked(hdev, &guard, &pairing.nearby, isolated);
    for (attempt = 0; !err && !complete && attempt < 64; ++attempt) {
        fsleep(30000);
        err = razer_dock_pairing_status_locked(hdev, &guard, &complete);
    }
    if (!err && !complete)
        err = -ETIMEDOUT;
    if (!err)
        err = razer_dock_state_pairing_phase(state, hdev, token, razer_dock_pairing_clock(), RAZER_DOCK_PAIR_VERIFYING);
    if (!err)
        err = razer_dock_pairing_verify(&call, &verified);
    if (err)
        razer_dock_pairing_failure(&call, err);
    else
        *identity = verified;
out:
    mutex_unlock(lock);
    return err;
}

int razer_dock_pairing_reconcile(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_token token, bool *empty, struct razer_dock_snapshot *identity)
{
    struct razer_dock_pairing_call call = {hdev, state, token};
    struct razer_dock_slots slots;
    struct razer_dock_snapshot verified = {0};
    bool is_empty = false;
    size_t i;
    int err;

    if (!hdev || !lock || !state || !empty || !identity)
        return -EINVAL;
    mutex_lock(lock);
    err = razer_dock_state_pairing_phase(state, hdev, token, razer_dock_pairing_clock(), RAZER_DOCK_PAIR_VERIFYING);
    if (err)
        goto out;
    err = razer_dock_pairing_inventory(&call, &slots);
    if (!err) {
        is_empty = razer_dock_pairing_empty(&slots) == 0;
        if (is_empty) {
            err = razer_dock_state_pairing_reconciled(state, hdev, token, true);
        } else if (!slots.count || !slots.slots[0].available || slots.slots[0].pid != 0xe8) {
            err = -EBUSY;
        } else {
            for (i = 1; i < slots.count; ++i)
                if (slots.slots[i].available || slots.slots[i].pid != 0xffff)
                    break;
            err = i < slots.count ? -EBUSY : razer_dock_pairing_verify(&call, &verified);
        }
    }
    if (err)
        razer_dock_pairing_failure(&call, err);
    else {
        *empty = is_empty;
        *identity = verified;
    }
out:
    mutex_unlock(lock);
    return err;
}
