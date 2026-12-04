# SPDX-License-Identifier: GPL-2.0-or-later

"""Pairing sessions added to the existing real USB/state/session harness."""

SCENARIOS = r"""
static struct razer_dock_pairing_snapshot pairing_snapshot(void)
{
    struct razer_dock_pairing_snapshot value;
    razer_dock_state_pairing_snapshot(f.device.dock, fake_boot_ms, &value); return value;
}
static void empty_step(void)
{
    struct step *step = enqueue(0x3f, 0xbf, 31, 4, 2);
    memcpy(step->response.arguments, (u8[]){1, 0, 255, 255}, 4);
    step->response.crc = checksum(&step->response);
}
static void scan_steps(void)
{
    empty_step(); struct step *step = enqueue(0x3f, 0x46, 1, 1, 2); step->args[0] = 1;
}
static struct razer_dock_token begin_scan(void)
{
    scan_steps(); struct razer_dock_token token;
    assert(razer_dock_pairing_scan(&f.hid[0], &f.device.lock, f.device.dock, pairing_snapshot().token, &token) == 0);
    assert(pairing_snapshot().phase == RAZER_DOCK_PAIR_SCANNING && !snapshot().identity_valid);
    return token;
}
static void result(u16 pid, u8 count)
{
    struct razer_dock_nearby start = {0}, end = {.complete = true, .count = count, .pids = {pid}};
    if (count == 2) end.pids[1] = pid;
    assert(razer_dock_state_pairing_report(f.device.dock, &f.hid[1], &start) == 1);
    assert(razer_dock_state_pairing_report(f.device.dock, &f.hid[1], &end) == 1);
}
static void pair_steps(int busy)
{
    empty_step(); struct step *step = enqueue(0x1f, 0x41, 3, 3, 2);
    step->args[0] = 1; step->args[2] = 0xe8;
    for (int i = 0; i < busy; ++i) enqueue(0xff, 0x86, 3, 3, 1);
    enqueue(0xff, 0x86, 3, 3, 2); verification(serial_a); status_step();
}
static void pairing_setup(void) { setup(); fake_boot_ms = 1000; }
static void test_pairing_success(void)
{
    pairing_setup(); struct razer_dock_token token = begin_scan(); result(0xe8, 1); pair_steps(2);
    struct razer_dock_snapshot identity; memset(&identity, 0xa5, sizeof(identity));
    assert(razer_dock_pairing_select(&f.hid[0], &f.device.lock, f.device.dock, token, true, &identity) == 0);
    assert(identity.identity_valid && identity.pid == 0xe8 && !strcmp(identity.serial, serial_a));
    assert(pairing_snapshot().phase == RAZER_DOCK_PAIR_VERIFIED); finish(13);
    /* An explicit reconciliation can discover a valid pre-existing pair without writing anything. */
    pairing_setup(); struct razer_dock_token original = pairing_snapshot().token;
    status_step(); verification(serial_a); status_step();
    bool empty = true;
    assert(razer_dock_pairing_reconcile(&f.hid[0], &f.device.lock, f.device.dock, original, &empty, &identity) == 0);
    assert(!empty && identity.identity_valid && pairing_snapshot().phase == RAZER_DOCK_PAIR_VERIFIED); finish(7);
}
static void test_pairing_rejections(void)
{
    for (int bad = 0; bad < 5; ++bad) {
        pairing_setup(); struct razer_dock_token token = begin_scan();
        result(bad == 0 ? 0xab : 0xe8, bad == 1 ? 2 : 1);
        struct razer_dock_snapshot identity; memset(&identity, 0xa5, sizeof(identity));
        if (bad == 2) ++token.generation;
        if (bad == 3) fake_boot_ms += 30000;
        assert(razer_dock_pairing_select(&f.hid[0], &f.device.lock, f.device.dock, token, bad != 4, &identity) < 0);
        assert(unchanged(&identity, sizeof(identity))); finish(2);
    }
    pairing_setup(); struct razer_dock_token token = pairing_snapshot().token, out;
    memset(&out, 0xa5, sizeof(out)); status_step(); /* Occupied: no scan command, no unpair. */
    assert(razer_dock_pairing_scan(&f.hid[0], &f.device.lock, f.device.dock, token, &out) == -EBUSY);
    assert(unchanged(&out, sizeof(out)) && pairing_snapshot().phase == RAZER_DOCK_PAIR_UNCERTAIN);
    bool empty = false; struct razer_dock_snapshot identity;
    empty_step();
    assert(razer_dock_pairing_reconcile(&f.hid[0], &f.device.lock, f.device.dock, pairing_snapshot().token, &empty, &identity) == 0);
    assert(empty && pairing_snapshot().phase == RAZER_DOCK_PAIR_IDLE); finish(2);
    pairing_setup(); token = begin_scan(); result(0xe8, 1);
    status_step(); memset(&identity, 0xa5, sizeof(identity)); /* Another pair appeared after discovery. */
    assert(razer_dock_pairing_select(&f.hid[0], &f.device.lock, f.device.dock, token, true, &identity) == -EBUSY);
    assert(unchanged(&identity, sizeof(identity))); finish(3);
}
static void test_pairing_uncertainty(void)
{
    for (int fault = 0; fault < 4; ++fault) {
        pairing_setup(); struct razer_dock_token token = begin_scan(); result(0xe8, 1);
        pair_steps(0); int expected;
        if (fault == 0) { steps[3].recv_error = -ETIMEDOUT; queued = 4; expected = -ETIMEDOUT; }
        else if (fault == 1) { steps[4].recv_error = -EBUSY; queued = 5; expected = -EBUSY; }
        else if (fault == 2) {
            memcpy(steps[8].response.arguments, serial_b, strlen(serial_b));
            steps[8].response.crc = checksum(&steps[8].response); queued = 9; expected = -ESTALE;
        } else { steps[10].recv_error = -ETIMEDOUT; queued = 11; expected = -ETIMEDOUT; }
        struct razer_dock_snapshot identity; memset(&identity, 0xa5, sizeof(identity));
        assert(razer_dock_pairing_select(&f.hid[0], &f.device.lock, f.device.dock, token, true, &identity) == expected);
        assert(unchanged(&identity, sizeof(identity)) && pairing_snapshot().phase == RAZER_DOCK_PAIR_UNCERTAIN);
        assert(!snapshot().identity_valid); finish(queued);
    }
    pairing_setup(); struct razer_dock_token token = begin_scan(); result(0xe8, 1);
    empty_step(); struct step *step = enqueue(0x1f, 0x41, 3, 3, 2); step->args[0] = 1; step->args[2] = 0xe8;
    for (int i = 0; i < 64; ++i) enqueue(0xff, 0x86, 3, 3, 1);
    struct razer_dock_snapshot identity; memset(&identity, 0xa5, sizeof(identity));
    assert(razer_dock_pairing_select(&f.hid[0], &f.device.lock, f.device.dock, token, true, &identity) == -ETIMEDOUT);
    assert(unchanged(&identity, sizeof(identity)) && !snapshot().identity_valid);
    assert(pairing_snapshot().phase == RAZER_DOCK_PAIR_UNCERTAIN);
    bool empty = false; empty_step();
    assert(razer_dock_pairing_reconcile(&f.hid[0], &f.device.lock, f.device.dock, token, &empty, &identity) == 0);
    assert(empty && pairing_snapshot().token.generation != token.generation); finish(69);
}
static void expire_pairing(size_t position)
{
    if (position == trigger) fake_boot_ms = pairing_snapshot().deadline_ms;
}
static void test_pairing_source_fences(void)
{
    for (action = 1; action <= 3; ++action) {
        for (trigger = 3; trigger <= 11; ++trigger) {
            pairing_setup(); struct razer_dock_token token = begin_scan(); result(0xe8, 1); pair_steps(0);
            queued = trigger; after_reply = change_route;
            struct razer_dock_snapshot identity; memset(&identity, 0xa5, sizeof(identity));
            assert(razer_dock_pairing_select(&f.hid[0], &f.device.lock, f.device.dock, token, true, &identity) < 0);
            assert(unchanged(&identity, sizeof(identity))); finish(trigger);
        }
    }
    for (trigger = 3; trigger <= 11; ++trigger) {
        pairing_setup(); struct razer_dock_token token = begin_scan(); result(0xe8, 1); pair_steps(0);
        queued = trigger; after_reply = expire_pairing;
        struct razer_dock_snapshot identity; memset(&identity, 0xa5, sizeof(identity));
        assert(razer_dock_pairing_select(&f.hid[0], &f.device.lock, f.device.dock, token, true, &identity) == -ETIME);
        assert(unchanged(&identity, sizeof(identity)) && !snapshot().identity_valid); finish(trigger);
    }
}
"""
