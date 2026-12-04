# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual shared state transitions with fake HID owners, clocks and source loss."""

import unittest
from unittest.mock import patch

from daemon.tests import test_dock_state as base


SCENARIOS = r"""
static void pairing_scenarios(void)
{
    struct fixture f; init(&f); acquire(&f); bind(&f);
    struct usb_host_endpoint ep = {.desc = {0x82, 3}};
    struct usb_host_interface alt = {.desc = {0, 1, 1}, .endpoint = &ep};
    struct usb_interface intf = {.dev = {.parent = &f.usb.dev}, .cur_altsetting = &alt};
    struct hid_device source = {.dev = {.parent = &intf.dev}, .bus = BUS_USB};
    atomic_init(&source.dev.refs, 1);
    struct razer_dock_pairing_snapshot current;
    struct razer_dock_token token;
    razer_dock_state_pairing_snapshot(f.state, 1000, &current);
    assert(razer_dock_state_pairing_begin(f.state, &f.hid, current.token, 1000, &token) == -EAGAIN);
    assert(razer_dock_state_source_bind(f.state, &source) == 0);
    razer_dock_state_pairing_snapshot(f.state, 1000, &current);
    assert(current.phase == RAZER_DOCK_PAIR_IDLE);
    struct razer_dock_token stale = current.token;
    assert(razer_dock_state_pairing_begin(f.state, &f.hid, stale, 1000, &token) == 0);
    assert(token.generation > stale.generation);
    assert(razer_dock_state_pairing_check(f.state, &f.hid, stale, 1000) == -ESTALE);
    assert(razer_dock_state_pairing_begin(f.state, &f.hid, token, 1000, &stale) == -EBUSY);
    assert(razer_dock_state_route_check(f.state, &f.hid, snapshot(f.state).token) == -EBUSY);
    struct razer_dock_nearby nearby = {.complete = true, .count = 1, .pids = {0xe8}};
    assert(razer_dock_state_pairing_report(f.state, &source, &nearby) == -EAGAIN);
    nearby = (struct razer_dock_nearby){0};
    assert(razer_dock_state_pairing_report(f.state, &f.hid, &nearby) == -ENODEV);
    assert(razer_dock_state_pairing_report(f.state, &source, &nearby) == 1);
    nearby = (struct razer_dock_nearby){.complete = true, .count = 1, .pids = {0xe8}};
    assert(razer_dock_state_pairing_report(f.state, &source, &nearby) == 1);
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, token, 2000, RAZER_DOCK_PAIR_SELECTING) == 0);
    assert(razer_dock_state_pairing_report(f.state, &source, &nearby) == 0); /* No late cache overwrite. */
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, token, 2000, RAZER_DOCK_PAIR_VERIFIED) == -ENODATA);
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, token, 2000, RAZER_DOCK_PAIR_VERIFYING) == 0);
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, token, 2000, RAZER_DOCK_PAIR_VERIFIED) == -ENODATA);
    confirm(&f, "TESTNAGA123");
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, token, 2000, RAZER_DOCK_PAIR_VERIFIED) == 0);
    razer_dock_state_pairing_snapshot(f.state, 2000, &current);
    assert(current.phase == RAZER_DOCK_PAIR_VERIFIED);
    assert(razer_dock_state_pairing_begin(f.state, &f.hid, token, 2000, &stale) == -EBUSY);
    assert(link_report(f.state, snapshot(f.state).token, false) == 1);
    razer_dock_state_pairing_snapshot(f.state, 2000, &current);
    assert(current.phase == RAZER_DOCK_PAIR_UNCERTAIN); /* Cached successful pair is not live readiness. */
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, token, 2000, RAZER_DOCK_PAIR_VERIFYING) == 0);
    assert(razer_dock_state_pairing_reconciled(f.state, &f.hid, token, true) == 0);
    razer_dock_state_pairing_snapshot(f.state, 2000, &current);
    assert(current.phase == RAZER_DOCK_PAIR_IDLE && current.token.generation != token.generation && !current.nearby.count);
    assert(razer_dock_state_pairing_begin(f.state, &f.hid, current.token, 3000, &token) == 0);
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, token, 4000, RAZER_DOCK_PAIR_VERIFYING) == -EBUSY);
    assert(razer_dock_state_pairing_check(f.state, &f.hid, token, 33000) == -ETIME);
    razer_dock_state_pairing_snapshot(f.state, 33000, &current);
    assert(current.phase == RAZER_DOCK_PAIR_UNCERTAIN);
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, token, 33000, RAZER_DOCK_PAIR_VERIFYING) == 0);
    assert(razer_dock_state_pairing_reconciled(f.state, &f.hid, token, true) == 0);
    razer_dock_state_pairing_snapshot(f.state, 34000, &current);
    assert(razer_dock_state_pairing_begin(f.state, &f.hid, current.token, 34000, &token) == 0);
    assert(razer_dock_state_source_unbind(f.state, &source) == 0);
    assert(razer_dock_state_pairing_report(f.state, &source, &nearby) == -ENODEV);
    assert(razer_dock_state_source_bind(f.state, &source) == 0);
    assert(razer_dock_state_pairing_check(f.state, &f.hid, token, 34000) == -ESTALE);
    razer_dock_state_pairing_snapshot(f.state, 34000, &current);
    assert(current.phase == RAZER_DOCK_PAIR_UNCERTAIN && !current.nearby.count);
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, token, 34000, RAZER_DOCK_PAIR_VERIFIED) == -ESTALE);
    assert(razer_dock_state_pairing_phase(f.state, &f.hid, current.token, 34000, RAZER_DOCK_PAIR_VERIFYING) == 0);
    assert(razer_dock_state_pairing_reconciled(f.state, &f.hid, current.token, true) == 0);
    f.state->pairing.token.generation = U64_MAX - 1;
    razer_dock_state_pairing_snapshot(f.state, 34000, &current);
    assert(razer_dock_state_pairing_begin(f.state, &f.hid, current.token, 34000, &token) == -EOVERFLOW);
    assert(razer_dock_state_source_unbind(f.state, &source) == 0);
    assert(razer_dock_state_source_bind(f.state, &source) == 0);
    assert(razer_dock_state_pairing_check(f.state, &f.hid, current.token, 34000) == -EOVERFLOW);
    assert(razer_dock_state_source_unbind(f.state, &source) == 0);
    assert(atomic_load(&source.dev.refs) == 1);
    finish(&f);
}
"""


class DockPairingStateTest(unittest.TestCase):
    def run_harness(self, compiler):
        harness = base.HARNESS.replace('int main(int argc, char **argv)', SCENARIOS + '\nint main(int argc, char **argv)')
        harness = harness.replace('assert(argc == 2); registry_mutex = &razer_dock_states_lock;',
                                  'assert(argc == 2); registry_mutex = &razer_dock_states_lock; pairing_scenarios();')
        with patch.object(base, 'HARNESS', harness):
            base.DockStateTest.run_harness(self, compiler)

    def test_gcc_pairing_state_and_existing_lifetimes(self):
        self.run_harness('cc')

    def test_clang_pairing_state_and_existing_lifetimes(self):
        self.run_harness('clang')
