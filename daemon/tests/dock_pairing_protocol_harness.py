# SPDX-License-Identifier: GPL-2.0-or-later

"""Scripted actual-source pairing protocol tests, no real USB endpoints."""

HARNESS = r"""
static int checks, fail_check;
static int current(void *context)
{
    assert(context == &checks && held);
    return ++checks == fail_check ? -ESTALE : 0;
}
static const struct razer_dock_guard guard = {current, &checks};
static void inventory(u16 pid, bool available)
{
    struct step *step = enqueue(0x3f, 0xbf, 31, 4, 2);
    memcpy(step->response.arguments, (u8[]){1, available, pid >> 8, pid & 255}, 4);
    step->response.crc = checksum(&step->response);
}
static void mutation(bool pair, u8 status)
{
    struct step *step = enqueue(pair ? 0x1f : 0x3f, pair ? 0x41 : 0x46, pair ? 3 : 1, pair ? 3 : 1, status);
    step->args[0] = 1;
    if (pair) step->args[2] = 0xe8;
}
static struct razer_dock_nearby candidate(void)
{
    return (struct razer_dock_nearby){.complete = true, .count = 1, .pids = {0xe8}};
}
static void test_nearby(void)
{
    u8 data[32] = {5, 0x37, 2, 1, 0, 0xab};
    struct razer_dock_nearby result;
    assert(razer_dock_decode_nearby(data, 16, &result) == 1 && result.complete && result.count == 1 && result.pids[0] == 0xab);
    for (int size = 0; size <= 32; ++size) {
        memset(&result, 0xa5, sizeof(result));
        int rc = razer_dock_decode_nearby(data, size, &result);
        assert(rc == (size == 0 ? 0 : size == 16 ? 1 : -EMSGSIZE));
        if (size != 16) assert(all_bytes(&result, sizeof(result), 0xa5));
        ++cases;
    }
    for (int flags = 0; flags < 256; ++flags) {
        data[2] = flags;
        assert(razer_dock_decode_nearby(data, 16, &result) == (flags == 2 ? 1 : -EPROTO));
        ++cases;
    }
    data[2] = 2;
    for (int count = 0; count < 256; ++count) {
        data[3] = count;
        assert(razer_dock_decode_nearby(data, 16, &result) == (count == 1 ? 1 : -EPROTO));
        ++cases;
    }
    data[3] = 1;
    for (int pid = 0; pid <= 65535; ++pid) {
        data[4] = pid >> 8; data[5] = pid;
        assert(razer_dock_decode_nearby(data, 16, &result) == (pid && pid != 65535 ? 1 : -EPROTO));
        ++cases;
    }
    memset(data + 4, 0, 28); data[3] = 0;
    for (int flags = 1; flags <= 2; ++flags) {
        data[2] = flags;
        assert(razer_dock_decode_nearby(data, 16, &result) == 1 && result.complete == (flags == 2) && !result.count);
    }
    data[2] = 2; data[3] = 6;
    for (int i = 0; i < 6; ++i) data[5 + i * 2] = 0xe8;
    assert(razer_dock_decode_nearby(data, 16, &result) == 1 && result.count == 6);
    for (int i = 0; i < 6; ++i) assert(result.pids[i] == 0xe8); /* Never deduplicate away ambiguity. */
    data[3] = 5; assert(razer_dock_decode_nearby(data, 16, &result) == -EPROTO);
    assert(razer_dock_decode_nearby(NULL, 1, &result) == -EINVAL);
    assert(razer_dock_decode_nearby(data, 16, NULL) == -EINVAL);
    data[1] = 9; assert(razer_dock_decode_nearby(data, 16, &result) == 0);
}
static void test_preconditions(void)
{
    for (int count = 0; count < 256; ++count) {
        struct razer_dock_slots slots = {.count = count};
        for (int i = 0; i < 26; ++i) slots.slots[i].pid = 0xffff;
        assert(razer_dock_pairing_empty(&slots) == (count && count <= 26 ? 0 : -EPROTO));
        ++cases;
    }
    assert(razer_dock_pairing_empty(NULL) == -EPROTO);
    for (int pair = 0; pair <= 1; ++pair) {
        for (int occupied = 0; occupied < 3; ++occupied) {
            inventory(occupied ? 0xe8 : 0, occupied == 2);
            struct razer_dock_nearby nearby = candidate();
            mutex_lock(&command_lock);
            int rc = pair ? razer_dock_pairing_select_locked(&hid, &guard, &nearby, true) : razer_dock_pairing_scan_locked(&hid, &guard);
            mutex_unlock(&command_lock);
            assert(rc == -EBUSY); finish_io(1);
        }
    }
    for (int invalid = 0; invalid < 6; ++invalid) {
        struct razer_dock_nearby nearby = candidate();
        if (invalid == 0) nearby.complete = false;
        if (invalid == 1) nearby.count = 0;
        if (invalid == 2) nearby.count = 2;
        if (invalid == 3) nearby.pids[0] = 0xab;
        if (invalid == 4) nearby.pids[1] = 0xe8;
        mutex_lock(&command_lock);
        assert(razer_dock_pairing_select_locked(&hid, &guard, &nearby, invalid != 5) == -EINVAL);
        mutex_unlock(&command_lock); finish_io(0);
    }
    mutex_lock(&command_lock);
    assert(razer_dock_pairing_scan_locked(&hid, NULL) == -EINVAL);
    assert(razer_dock_pairing_select_locked(&hid, &guard, NULL, true) == -EINVAL);
    mutex_unlock(&command_lock); finish_io(0);
}
static void test_commands(void)
{
    for (int pair = 0; pair <= 1; ++pair) {
        for (int fault = 0; fault < 7; ++fault) {
            checks = 0; fail_check = 0;
            inventory(0xffff, false); mutation(pair, fault == 1 ? 1 : fault == 2 ? 5 : 2);
            const int expected[] = {0, -EBUSY, -EOPNOTSUPP, -ETIMEDOUT, -EBADMSG, -EPROTO, -EMSGSIZE};
            if (fault == 3) steps[1].recv_error = -ETIMEDOUT;
            if (fault == 4) steps[1].response.crc ^= 1;
            if (fault == 5) steps[1].response.transaction_id.id ^= 1;
            if (fault == 6) { steps[1].response.data_size = 0; steps[1].response.crc = checksum(&steps[1].response); }
            struct razer_dock_nearby nearby = candidate();
            mutex_lock(&command_lock);
            int rc = pair ? razer_dock_pairing_select_locked(&hid, &guard, &nearby, true) : razer_dock_pairing_scan_locked(&hid, &guard);
            mutex_unlock(&command_lock);
            assert(rc == expected[fault] && checks == 4); finish_io(2);
        }
        for (fail_check = 1; fail_check <= 4; ++fail_check) {
            checks = 0;
            int sent = fail_check / 2;
            if (sent) inventory(0xffff, false);
            if (sent == 2) mutation(pair, 2);
            struct razer_dock_nearby nearby = candidate();
            mutex_lock(&command_lock);
            int rc = pair ? razer_dock_pairing_select_locked(&hid, &guard, &nearby, true) : razer_dock_pairing_scan_locked(&hid, &guard);
            mutex_unlock(&command_lock);
            assert(rc == -ESTALE && checks == fail_check); finish_io(sent);
        }
        fail_check = 0;
    }
}
static void test_status(void)
{
    for (int fault = 0; fault < 9; ++fault) {
        struct step *step = enqueue(0xff, 0x86, 3, 3, fault == 0 ? 1 : fault == 3 ? 5 : 2);
        bool complete = true;
        const int errors[] = {0, 0, -EBUSY, -EOPNOTSUPP, -EBADMSG, -EPROTO, -EMSGSIZE, -ESTALE, -ETIMEDOUT};
        if (fault == 2) step->recv_error = -EBUSY; /* NOT a validated firmware BUSY. */
        if (fault == 4) step->response.crc ^= 1;
        if (fault == 5) step->response.transaction_id.id ^= 1;
        if (fault == 6) { step->response.data_size = 0; step->response.crc = checksum(&step->response); }
        if (fault == 8) step->send_error = -ETIMEDOUT;
        checks = 0; fail_check = fault == 7 ? 2 : 0;
        mutex_lock(&command_lock);
        assert(razer_dock_pairing_status_locked(&hid, &guard, &complete) == errors[fault]);
        mutex_unlock(&command_lock);
        assert(complete == (fault != 0)); finish_io(1);
    }
    fail_check = 0;
    mutex_lock(&command_lock);
    bool complete;
    assert(razer_dock_pairing_status_locked(&hid, NULL, &complete) == -EINVAL);
    assert(razer_dock_pairing_status_locked(&hid, &guard, NULL) == -EINVAL);
    mutex_unlock(&command_lock); finish_io(0);
}
int main(void)
{
    const struct rlimit no_core = {0, 0}; assert(setrlimit(RLIMIT_CORE, &no_core) == 0);
    test_nearby(); test_preconditions(); test_commands(); test_status();
    assert(!sends && !held && !queued && !ack_paused && !contender_waiting);
    printf("%d fake dock pairing protocol cases passed\n", cases);
    return 0;
}
"""
