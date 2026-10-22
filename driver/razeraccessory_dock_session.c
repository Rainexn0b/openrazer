// SPDX-License-Identifier: GPL-2.0-or-later
/* On-demand verified slot-1 Naga sessions. Never pair, scan or retry writes. */

#include <linux/errno.h>
#include <linux/kernel.h>
#include <linux/mutex.h>
#include <linux/string.h>

#include "razercommon.h"
#include "razerchromacommon.h"
#include "razeraccessory_dock_session.h"

struct razer_dock_session {
    struct hid_device *hdev;
    struct razer_dock_state *state;
    struct razer_dock_token token;
    const char *expected_serial;
};

static int razer_dock_parse_number(const char *text, u64 *number)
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

int razer_dock_parse_poll_target(const char *buf, size_t count, struct razer_dock_poll_target *target)
{
    struct razer_dock_poll_target decoded = {0};
    struct razer_report serial = {0};
    char text[RAZER_DOCK_POLL_TEXT_MAX], *cursor = text, *parts[7];
    u64 rate;
    size_t i, length;
    int err;

    if (!buf || !target || !count || count >= sizeof(text) || memchr(buf, '\0', count))
        return -EINVAL;
    memcpy(text, buf, count);
    if (text[count - 1] == '\n')
        --count;
    text[count] = '\0';
    for (i = 0; i < ARRAY_SIZE(parts); ++i) {
        parts[i] = strsep(&cursor, ":");
        if (!parts[i])
            return -EINVAL;
    }
    if (cursor || strcmp(parts[0], "1") || strcmp(parts[3], "1") || strcmp(parts[4], "00e8"))
        return -EINVAL;
    err = razer_dock_parse_number(parts[1], &decoded.token.instance);
    if (!err)
        err = razer_dock_parse_number(parts[2], &decoded.token.generation);
    if (!err)
        err = razer_dock_parse_number(parts[6], &rate);
    if (err)
        return err;
    if (rate > 65535 || !razer_dock_poll_rate_supported(rate))
        return -EINVAL;
    decoded.rate = rate;
    length = strlen(parts[5]);
    if (!length || length > RAZER_DOCK_SERIAL_MAX)
        return -EINVAL;
    serial.data_size = length;
    memcpy(serial.arguments, parts[5], length);
    err = razer_dock_decode_serial(&serial, decoded.serial, sizeof(decoded.serial));
    if (err)
        return err;
    *target = decoded;
    return 0;
}

static int razer_dock_session_guard(void *context)
{
    struct razer_dock_session *session = context;
    struct razer_dock_snapshot snapshot;
    int err;

    err = razer_dock_state_route_check(session->state, session->hdev, session->token);
    if (err)
        return err;
    if (session->expected_serial) {
        err = razer_dock_state_check(session->state, session->token);
        if (err)
            return err;
        razer_dock_state_snapshot(session->state, &snapshot);
        if (snapshot.token.instance != session->token.instance || snapshot.token.generation != session->token.generation ||
            strcmp(snapshot.serial, session->expected_serial))
            return -ESTALE;
    }
    return 0;
}

static int razer_dock_session_slots(struct razer_dock_session *session, struct razer_report *response)
{
    struct razer_report request = get_razer_report(0x00, 0xbf, 0x1f);
    struct razer_dock_guard guard = {razer_dock_session_guard, session};
    struct razer_dock_slots slots;
    int err;

    err = razer_dock_exchange_locked(session->hdev, RAZER_DOCK_STATUS, &request, response, 1, NULL, &guard);
    if (!err)
        err = razer_dock_decode_slots(response, &slots);
    if (err)
        return err;
    if (!slots.count || !slots.slots[0].available)
        return -ENODEV;
    return slots.slots[0].pid == 0x00e8 ? 0 : -EOPNOTSUPP;
}

static int razer_dock_session_serial(struct razer_dock_session *session, struct razer_report *response, char *serial)
{
    struct razer_report request = razer_chroma_standard_get_serial();
    struct razer_dock_guard guard = {razer_dock_session_guard, session};
    int err;

    err = razer_dock_exchange_locked(session->hdev, RAZER_DOCK_MOUSE, &request, response, RAZER_DOCK_SERIAL_MAX, NULL, &guard);
    return err ? err : razer_dock_decode_serial(response, serial, RAZER_DOCK_SERIAL_MAX + 1);
}

static int razer_dock_session_verify(struct razer_dock_session *session, struct razer_dock_snapshot *identity)
{
    struct razer_report before, middle, after, first, last;
    char a[RAZER_DOCK_SERIAL_MAX + 1] = {0}, b[RAZER_DOCK_SERIAL_MAX + 1] = {0};
    int err;

    err = razer_dock_session_slots(session, &before);
    if (!err)
        err = razer_dock_session_serial(session, &first, a);
    if (!err && session->expected_serial && strcmp(a, session->expected_serial))
        err = -ESTALE;
    if (!err)
        err = razer_dock_session_slots(session, &middle);
    if (!err)
        err = razer_dock_session_serial(session, &last, b);
    if (!err && strcmp(a, b))
        err = -ESTALE;
    if (!err)
        err = razer_dock_session_slots(session, &after);
    if (err)
        return err;
    err = razer_dock_state_confirm(session->state, session->token, &before, &last, &after, identity);
    if (!err)
        session->token = identity->token;
    return err;
}

static int razer_dock_session_fail(struct razer_dock_session *session, int err)
{
    struct razer_dock_snapshot snapshot;

    /* Do not turn a confirmed DOWN into UNKNOWN and thereby authorize a query
     * to a known-disconnected mouse on the next attempt. Stale invalidation is
     * also token-checked, so it cannot erase a newer owner's observation.
     */
    razer_dock_state_snapshot(session->state, &snapshot);
    if (snapshot.link != RAZER_DOCK_LINK_DOWN)
        razer_dock_state_invalidate(session->state, session->token);
    return err;
}

static struct razer_dock_session razer_dock_session_begin(struct hid_device *hdev, struct razer_dock_state *state)
{
    struct razer_dock_snapshot snapshot;
    struct razer_dock_session session = { .hdev = hdev, .state = state };

    razer_dock_state_snapshot(state, &snapshot);
    session.token = snapshot.token;
    return session;
}

int razer_dock_session_identity(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_snapshot *identity)
{
    struct razer_dock_session session;
    struct razer_dock_snapshot verified;
    int err;

    if (!hdev || !lock || !state || !identity)
        return -EINVAL;
    session = razer_dock_session_begin(hdev, state);
    mutex_lock(lock);
    err = razer_dock_session_guard(&session);
    if (err) {
        mutex_unlock(lock);
        return err;
    }
    err = razer_dock_session_verify(&session, &verified);
    if (!err)
        err = razer_dock_session_guard(&session);
    if (err)
        razer_dock_session_fail(&session, err);
    else
        *identity = verified;
    mutex_unlock(lock);
    return err;
}

int razer_dock_session_get_poll(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_snapshot *identity, u16 *rate)
{
    struct razer_dock_session session;
    struct razer_dock_snapshot verified, final;
    struct razer_dock_guard guard = {razer_dock_session_guard, &session};
    u16 observed;
    int err;

    if (!hdev || !lock || !state || !identity || !rate)
        return -EINVAL;
    session = razer_dock_session_begin(hdev, state);
    mutex_lock(lock);
    err = razer_dock_session_guard(&session);
    if (err) {
        mutex_unlock(lock);
        return err;
    }
    err = razer_dock_session_verify(&session, &verified);
    if (!err) {
        session.expected_serial = verified.serial;
        err = razer_dock_get_poll_rate_locked(hdev, &observed, &guard);
    }
    if (!err)
        err = razer_dock_session_verify(&session, &final);
    if (!err)
        err = razer_dock_session_guard(&session);
    if (err) {
        razer_dock_session_fail(&session, err);
    } else {
        *identity = final;
        *rate = observed;
    }
    mutex_unlock(lock);
    return err;
}

int razer_dock_session_set_poll(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, const struct razer_dock_poll_target *target)
{
    struct razer_dock_session session;
    struct razer_dock_snapshot verified;
    struct razer_dock_guard guard = {razer_dock_session_guard, &session};
    int err;

    if (!hdev || !lock || !state || !target || !razer_dock_poll_rate_supported(target->rate) ||
        !target->serial[0] || !memchr(target->serial, '\0', sizeof(target->serial)))
        return -EINVAL;
    session.hdev = hdev;
    session.state = state;
    session.token = target->token;
    session.expected_serial = target->serial;
    mutex_lock(lock);
    /* Reject an invalid/stale requested target without invalidating an otherwise
     * valid observation. Only a verification attempt can make it unknown.
     */
    err = razer_dock_session_guard(&session);
    if (err) {
        mutex_unlock(lock);
        return err;
    }
    err = razer_dock_session_verify(&session, &verified);
    if (!err)
        err = razer_dock_set_poll_rate_locked(hdev, target->rate, &guard);
    if (!err)
        err = razer_dock_session_verify(&session, &verified);
    if (!err)
        err = razer_dock_session_guard(&session);
    if (err)
        razer_dock_session_fail(&session, err);
    mutex_unlock(lock);
    return err;
}
