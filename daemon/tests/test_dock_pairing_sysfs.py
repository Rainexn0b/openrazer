# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual sysfs/parser/raw state paths, fake USB/clock and no real device nodes."""

from daemon.tests import test_dock_pairing_session as base


STUBS = r"""
#define DEVICE_ATTR(_name, _mode, _read, _write) struct device_attribute dev_attr_##_name = {.attr = {.name = #_name}}
"""

SCENARIOS = r"""
static void request_text(char *text, struct razer_dock_token token, bool select)
{
    snprintf(text, 128, "1:%llu:%llu%s\n", (unsigned long long)token.instance,
             (unsigned long long)token.generation, select ? ":00e8:isolated" : "");
}
static void test_pairing_parser(void)
{
    const char *bad[] = {"", "1", "1:0:1", "1:1:0", "1:01:1", "1:1:+1", "1:1: 1", "2:1:1", "1:1:1:extra",
        "1:18446744073709551616:1", "1:1:18446744073709551616", "1:1:1\n\n", "1:1:1\r\n"};
    struct razer_dock_token token;
    for (int select = 0; select <= 1; ++select) {
        for (size_t i = 0; i < ARRAY_SIZE(bad); ++i) {
            char text[128]; snprintf(text, sizeof(text), "%s%s", bad[i], select ? ":00e8:isolated" : "");
            memset(&token, 0xa5, sizeof(token));
            assert(razer_dock_parse_pairing_request(text, strlen(text), select, &token) < 0);
            assert(unchanged(&token, sizeof(token))); ++cases;
        }
        char text[128]; request_text(text, (struct razer_dock_token){U64_MAX, U64_MAX}, select);
        assert(razer_dock_parse_pairing_request(text, strlen(text), select, &token) == 0);
        assert(token.instance == U64_MAX && token.generation == U64_MAX);
        assert(razer_dock_parse_pairing_request(text, strlen(text) + 1, select, &token) == -EINVAL);
        assert(razer_dock_parse_pairing_request(NULL, 1, select, &token) == -EINVAL);
        assert(razer_dock_parse_pairing_request(text, strlen(text), select, NULL) == -EINVAL);
    }
    const char *wrong[] = {"1:1:1:00ab:isolated", "1:1:1:00e8:true", "1:1:1:00E8:isolated", "1:1:1:00e8:isolated:extra"};
    for (size_t i = 0; i < ARRAY_SIZE(wrong); ++i)
        assert(razer_dock_parse_pairing_request(wrong[i], strlen(wrong[i]), true, &token) == -EINVAL);
}
static void test_pairing_files(void)
{
    pairing_setup(); char text[128], output[256], expected[256];
    struct razer_dock_token token = pairing_snapshot().token;
    snprintf(expected, sizeof(expected), "1:%llu:%llu:0:0:0:-\n", (unsigned long long)token.instance, (unsigned long long)token.generation);
    assert(razer_pairing_read(&f.hid[0].dev, &dev_attr_pairing_state, output) == (ssize_t)strlen(expected));
    assert(!strcmp(output, expected) && !sends); /* Passive and coherent, no RF. */
    request_text(text, token, false); scan_steps();
    assert(razer_pairing_write(&f.hid[0].dev, &dev_attr_pairing_scan, text, strlen(text)) == (ssize_t)strlen(text));
    token = pairing_snapshot().token;
    u8 start[16] = {5, 0x37, 1}, end[16] = {5, 0x37, 2, 1, 0, 0xe8};
    assert(razer_dock_state_source_report(f.device.dock, &f.hid[1], end, 16) == -EAGAIN);
    assert(razer_dock_state_source_report(f.device.dock, &f.hid[1], start, 16) == 1);
    assert(razer_dock_state_source_report(f.device.dock, &f.hid[1], end, 15) == -EMSGSIZE);
    assert(razer_dock_state_source_report(f.device.dock, &f.hid[0], end, 16) == -ENODEV);
    assert(razer_dock_state_source_report(f.device.dock, &f.hid[1], end, 16) == 1);
    snprintf(expected, sizeof(expected), "1:%llu:%llu:2:1:00e8:0:-\n", (unsigned long long)token.instance, (unsigned long long)token.generation);
    assert(razer_pairing_read(&f.hid[0].dev, &dev_attr_pairing_state, output) == (ssize_t)strlen(expected));
    assert(!strcmp(output, expected) && sends == 2);
    request_text(text, token, true); pair_steps(0);
    assert(razer_pairing_write(&f.hid[0].dev, &dev_attr_pairing_select, text, strlen(text)) == (ssize_t)strlen(text));
    snprintf(expected, sizeof(expected), "1:%llu:%llu:5:0:%llu:%s\n", (unsigned long long)token.instance,
             (unsigned long long)token.generation, (unsigned long long)snapshot().token.generation, serial_a);
    assert(razer_pairing_read(&f.hid[0].dev, &dev_attr_pairing_state, output) == (ssize_t)strlen(expected));
    assert(!strcmp(output, expected) && sends == 11);
    u8 down[16] = {5, 9, 2};
    assert(razer_dock_state_source_report(f.device.dock, &f.hid[1], down, 16) == 1);
    snprintf(expected, sizeof(expected), "1:%llu:%llu:6:0:0:-\n", (unsigned long long)token.instance, (unsigned long long)token.generation);
    assert(razer_pairing_read(&f.hid[0].dev, &dev_attr_pairing_state, output) == (ssize_t)strlen(expected));
    assert(!strcmp(output, expected)); finish(11);
    pairing_setup(); token = pairing_snapshot().token; request_text(text, token, false);
    f.device.dock_ready = false;
    assert(razer_pairing_read(&f.hid[0].dev, &dev_attr_pairing_state, output) == -EAGAIN);
    assert(razer_pairing_write(&f.hid[0].dev, &dev_attr_pairing_scan, text, strlen(text)) == -EAGAIN);
    f.device.dock_ready = true;
    assert(razer_pairing_write(&f.hid[0].dev, &dev_attr_pairing_state, text, strlen(text)) == -EINVAL);
    empty_step();
    assert(razer_pairing_write(&f.hid[0].dev, &dev_attr_pairing_reconcile, text, strlen(text)) == (ssize_t)strlen(text));
    assert(pairing_snapshot().phase == RAZER_DOCK_PAIR_IDLE && pairing_snapshot().token.generation != token.generation); finish(1);
}
static int raw_spin_count;
static void replace_scan_during_decode(spinlock_t *lock)
{
    if (lock != &f.device.dock->lock || ++raw_spin_count != 2) return;
    before_spin = NULL;
    assert(razer_dock_state_invalidate(f.device.dock, snapshot().token) == 0);
    struct razer_dock_token token = pairing_snapshot().token, started;
    assert(razer_dock_state_pairing_phase(f.device.dock, &f.hid[0], token, fake_boot_ms, RAZER_DOCK_PAIR_VERIFYING) == 0);
    assert(razer_dock_state_pairing_reconciled(f.device.dock, &f.hid[0], token, true) == 0);
    assert(razer_dock_state_pairing_begin(f.device.dock, &f.hid[0], pairing_snapshot().token, fake_boot_ms, &started) == 0);
}
static void test_pairing_raw_generation(void)
{
    pairing_setup(); begin_scan();
    u8 start[16] = {5, 0x37, 1}; raw_spin_count = 0;
    before_spin = replace_scan_during_decode;
    assert(razer_dock_state_source_report(f.device.dock, &f.hid[1], start, 16) == -ESTALE);
    assert(!pairing_snapshot().announcement_started && pairing_snapshot().phase == RAZER_DOCK_PAIR_SCANNING);
    assert(before_spin == NULL); finish(2);
}
"""


class DockPairingSysfsTest(base.DockPairingSessionTest):
    extra_sources = ('razeraccessory_pairing_sysfs.c',)
    extra_stubs = STUBS
    extra_scenarios = SCENARIOS
    extra_run = 'test_pairing_parser(); test_pairing_files(); test_pairing_raw_generation();'
