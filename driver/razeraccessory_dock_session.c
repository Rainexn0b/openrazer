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
    const struct razer_dock_guard *additional_guard;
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

static int razer_dock_parse_header(char **parts, struct razer_dock_token *token)
{
    int err;

    if (strcmp(parts[0], "1") || strcmp(parts[3], "1") || strcmp(parts[4], "00e8"))
        return -EINVAL;
    err = razer_dock_parse_number(parts[1], &token->instance);
    return err ? err : razer_dock_parse_number(parts[2], &token->generation);
}

static int razer_dock_parse_target_serial(const char *text, char *output)
{
    struct razer_report serial = {0};
    size_t length = strlen(text);

    if (!length || length > RAZER_DOCK_SERIAL_MAX)
        return -EINVAL;
    serial.data_size = length;
    memcpy(serial.arguments, text, length);
    return razer_dock_decode_serial(&serial, output, RAZER_DOCK_SERIAL_MAX + 1);
}

int razer_dock_parse_poll_target(const char *buf, size_t count, struct razer_dock_poll_target *target)
{
    struct razer_dock_poll_target decoded = {0};
    char text[RAZER_DOCK_POLL_TEXT_MAX], *cursor = text, *parts[7];
    u64 rate;
    size_t i;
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
    if (cursor)
        return -EINVAL;
    err = razer_dock_parse_header(parts, &decoded.token);
    if (!err)
        err = razer_dock_parse_number(parts[6], &rate);
    if (err)
        return err;
    if (rate > 65535 || !razer_dock_poll_rate_supported(rate))
        return -EINVAL;
    decoded.rate = rate;
    err = razer_dock_parse_target_serial(parts[5], decoded.serial);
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

    if (session->additional_guard) {
        err = session->additional_guard->check(session->additional_guard->context);
        if (err)
            return err;
    }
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

typedef int (*razer_dock_session_action)(struct hid_device *, const struct razer_dock_guard *, void *);

/* One lifetime/identity fence for every operation, including future settings.
 * The caller validates arguments and keeps action results local until success.
 */
static int razer_dock_session_run(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, const struct razer_dock_token *token, const char *serial, razer_dock_session_action action, void *context, struct razer_dock_snapshot *identity)
{
    struct razer_dock_session session = {0};
    struct razer_dock_snapshot verified, final;
    struct razer_dock_guard guard = {razer_dock_session_guard, &session};
    int err;

    if (token) {
        session.hdev = hdev;
        session.state = state;
        session.token = *token;
        session.expected_serial = serial;
    } else {
        session = razer_dock_session_begin(hdev, state);
    }
    mutex_lock(lock);
    err = razer_dock_session_guard(&session);
    if (err) {
        mutex_unlock(lock);
        return err;
    }
    err = razer_dock_session_verify(&session, &verified);
    if (!err && action) {
        if (!session.expected_serial)
            session.expected_serial = verified.serial;
        err = action(hdev, &guard, context);
        if (!err)
            err = razer_dock_session_verify(&session, &final);
    }
    if (!err)
        err = razer_dock_session_guard(&session);
    if (err)
        razer_dock_session_fail(&session, err);
    else if (identity)
        *identity = action ? final : verified;
    mutex_unlock(lock);
    return err;
}

int razer_dock_session_identity(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_snapshot *identity)
{
    if (!hdev || !lock || !state || !identity)
        return -EINVAL;
    return razer_dock_session_run(hdev, lock, state, NULL, NULL, NULL, NULL, identity);
}

int razer_dock_session_pairing_identity_locked(struct hid_device *hdev, struct razer_dock_state *state, struct razer_dock_token token, u64 now_ms, const struct razer_dock_guard *guard, struct razer_dock_snapshot *identity)
{
    struct razer_dock_pairing_snapshot pairing;
    struct razer_dock_snapshot verified;
    struct razer_dock_session session;
    int err;

    if (!hdev || !state || !identity || !guard || !guard->check)
        return -EINVAL;
    err = razer_dock_state_pairing_check(state, hdev, token, now_ms);
    if (err)
        return err;
    razer_dock_state_pairing_snapshot(state, now_ms, &pairing);
    if (pairing.phase != RAZER_DOCK_PAIR_VERIFYING)
        return -EBUSY;
    session = razer_dock_session_begin(hdev, state);
    session.additional_guard = guard;
    err = razer_dock_session_guard(&session);
    if (!err)
        err = razer_dock_session_verify(&session, &verified);
    if (!err)
        err = razer_dock_session_guard(&session);
    if (!err)
        err = razer_dock_state_pairing_check(state, hdev, token, now_ms);
    if (!err)
        *identity = verified;
    return err;
}

static int razer_dock_session_read_poll(struct hid_device *hdev, const struct razer_dock_guard *guard, void *context)
{
    return razer_dock_get_poll_rate_locked(hdev, context, guard);
}

int razer_dock_session_get_poll(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, struct razer_dock_snapshot *identity, u16 *rate)
{
    u16 observed;
    int err;

    if (!hdev || !lock || !state || !identity || !rate)
        return -EINVAL;
    err = razer_dock_session_run(hdev, lock, state, NULL, NULL, razer_dock_session_read_poll, &observed, identity);
    if (!err)
        *rate = observed;
    return err;
}

static int razer_dock_session_write_poll(struct hid_device *hdev, const struct razer_dock_guard *guard, void *context)
{
    const u16 *rate = context;

    return razer_dock_set_poll_rate_locked(hdev, *rate, guard);
}

int razer_dock_session_set_poll(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, const struct razer_dock_poll_target *target)
{
    u16 rate;

    if (!hdev || !lock || !state || !target || !razer_dock_poll_rate_supported(target->rate) ||
        !target->serial[0] || !memchr(target->serial, '\0', sizeof(target->serial)))
        return -EINVAL;
    rate = target->rate;
    return razer_dock_session_run(hdev, lock, state, &target->token, target->serial, razer_dock_session_write_poll, &rate, NULL);
}

int razer_dock_parse_setting_target(enum razer_dock_setting_kind kind, const char *buf, size_t count, struct razer_dock_setting_target *target)
{
    struct razer_dock_setting_target decoded = { .kind = kind };
    char text[RAZER_DOCK_SETTING_TEXT_MAX], *cursor = text, *parts[6], *part;
    unsigned int i;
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
    if (!cursor)
        return -EINVAL;
    err = razer_dock_parse_header(parts, &decoded.token);
    if (!err)
        err = razer_dock_parse_target_serial(parts[5], decoded.serial);
    if (err)
        return err;
    while ((part = strsep(&cursor, ":"))) {
        u64 number = 0;

        if (decoded.value.count == ARRAY_SIZE(decoded.value.items))
            return -EINVAL;
        if (strcmp(part, "0")) {
            err = razer_dock_parse_number(part, &number);
            if (err)
                return err;
        }
        if (number > 65535)
            return -ERANGE;
        decoded.value.items[decoded.value.count++] = number;
    }
    err = razer_dock_setting_validate(kind, &decoded.value);
    if (err)
        return err;
    *target = decoded;
    return 0;
}

struct razer_dock_setting_action {
    enum razer_dock_setting_kind kind;
    struct razer_dock_setting_value value;
};

static int razer_dock_session_read_setting(struct hid_device *hdev, const struct razer_dock_guard *guard, void *context)
{
    struct razer_dock_setting_action *action = context;

    return razer_dock_setting_get_locked(hdev, guard, action->kind, &action->value);
}

static int razer_dock_session_write_setting(struct hid_device *hdev, const struct razer_dock_guard *guard, void *context)
{
    struct razer_dock_setting_action *action = context;

    return razer_dock_setting_set_locked(hdev, guard, action->kind, &action->value);
}

int razer_dock_session_get_setting(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, enum razer_dock_setting_kind kind, struct razer_dock_snapshot *identity, struct razer_dock_setting_value *value)
{
    struct razer_dock_setting_action action = { .kind = kind };
    int err;

    if (!hdev || !lock || !state || !identity || !value || (unsigned int)kind > RAZER_DOCK_LIGHTING)
        return -EINVAL;
    if (kind == RAZER_DOCK_LIGHTING)
        return -EOPNOTSUPP;
    err = razer_dock_session_run(hdev, lock, state, NULL, NULL, razer_dock_session_read_setting, &action, identity);
    if (!err)
        *value = action.value;
    return err;
}

int razer_dock_session_set_setting(struct hid_device *hdev, struct mutex *lock, struct razer_dock_state *state, const struct razer_dock_setting_target *target)
{
    struct razer_dock_setting_action action;
    int err;

    if (!hdev || !lock || !state || !target || !target->serial[0] || !memchr(target->serial, '\0', sizeof(target->serial)))
        return -EINVAL;
    err = razer_dock_setting_validate(target->kind, &target->value);
    if (err)
        return err;
    action.kind = target->kind;
    action.value = target->value;
    return razer_dock_session_run(hdev, lock, state, &target->token, target->serial, razer_dock_session_write_setting, &action, NULL);
}
