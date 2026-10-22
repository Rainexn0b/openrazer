# SPDX-License-Identifier: GPL-2.0-or-later

"""Exact Naga settings wire scripts extend the real guarded-session harness."""

import unittest

import daemon.tests.test_dock_session as session_harness


EXTRA = r"""
static const char *setting_names[] = {
    "mouse_dpi", "mouse_dpi_stages", "mouse_scroll_mode", "mouse_scroll_acceleration", "mouse_scroll_smart_reel",
    "mouse_matrix_brightness", "mouse_scroll_led_brightness", "mouse_logo_led_brightness", "mouse_lighting"
};
static struct razer_dock_setting_value sample(int kind)
{
    if (kind == 0) return (struct razer_dock_setting_value){2, {50000, 100}};
    if (kind == 1) return (struct razer_dock_setting_value){12, {5, 5, 100, 50000, 800, 1600, 3200, 6400, 12800, 25600, 50000, 100}};
    return (struct razer_dock_setting_value){1, {kind == 2 ? 2 : kind <= 4 ? 1 : 255}};
}
static struct step *wire_step(u8 cls, u8 command, u8 size, u8 response_size)
{
    struct step *step = enqueue(0x1f, command, size, response_size, 2);
    step->command_class = step->response.command_class = cls;
    step->response.crc = checksum(&step->response); return step;
}
static void put16(u8 *bytes, u16 value) { bytes[0] = value >> 8; bytes[1] = value; }
static void setting_script(int kind, const struct razer_dock_setting_value *value, bool write)
{
    u8 cls = kind <= 1 ? 4 : kind <= 4 ? 2 : 15;
    u8 command = kind == 0 ? 5 : kind == 1 ? 6 : kind == 2 ? 0x30 : kind == 3 ? 0x16 : kind == 4 ? 0x17 : 4;
    u8 size = kind == 0 ? 7 : kind == 1 ? 38 : kind <= 4 ? write && kind == 4 ? 80 : 2 : 3;
    struct step *step = wire_step(cls, write ? command : command | 0x80, size, write ? 0 : kind == 0 ? 5 : kind == 1 ? 38 : size);
    step->args[0] = 1;
    u8 *bytes = write ? step->args : step->response.arguments;
    bytes[0] = 1;
    if (kind == 0) {
        put16(&bytes[1], value->items[0]); put16(&bytes[3], value->items[1]);
    } else if (kind == 1) {
        bytes[1] = value->items[0]; bytes[2] = value->items[1];
        for (int i = 0; i < value->items[1]; ++i) {
            bytes[3 + 7 * i] = i;
            put16(&bytes[4 + 7 * i], value->items[2 + 2 * i]); put16(&bytes[6 + 7 * i], value->items[3 + 2 * i]);
        }
    } else if (kind <= 4) {
        bytes[1] = value->items[0];
    } else {
        step->args[1] = kind == 5 ? 0 : kind == 6 ? 1 : 4;
        bytes[1] = step->args[1]; bytes[2] = value->items[0];
    }
    step->response.crc = checksum(&step->response);
}
static size_t target_text(char *text, const struct razer_dock_poll_target *target, const struct razer_dock_setting_value *value)
{
    size_t length = snprintf(text, 256, "1:%llu:%llu:1:00e8:%s", (unsigned long long)target->token.instance,
                             (unsigned long long)target->token.generation, target->serial);
    for (unsigned int i = 0; i < value->count; ++i) length += snprintf(text + length, 256 - length, ":%u", value->items[i]);
    text[length++] = '\n'; text[length] = 0; return length;
}
static struct razer_dock_setting_value light_sample(int zone, int effect)
{
    struct razer_dock_setting_value value = {2, {zone, effect}};
    if (effect == 1 || effect == 4) { value.count = 5; value.items[2] = 1; value.items[3] = 128; value.items[4] = 255; }
    if (effect == 5) { value.count = 8; for (int i = 2; i < 8; ++i) value.items[i] = i * 17; }
    if (effect == 6) { value.count = 6; value.items[2] = 4; value.items[3] = 0; value.items[4] = 128; value.items[5] = 255; }
    if (effect == 7) { value.count = 3; value.items[2] = 2; }
    return value;
}
static int lighting_script(const struct razer_dock_setting_value *value)
{
    int zone = value->items[0], effect = value->items[1], led = zone == 0 ? 0 : zone == 1 ? 1 : 4;
    if (zone == 3) {
        struct step *step = wire_step(15, effect == 8 ? 2 : 3, effect == 8 ? 12 : 5 + 3 * (value->items[3] - value->items[2] + 1), 0);
        if (effect == 8) step->args[2] = 8;
        else {
            step->args[3] = value->items[2]; step->args[4] = value->items[3];
            for (int i = 4; i < value->count; ++i) step->args[i + 1] = value->items[i];
        }
        return 1;
    }
    if (zone == 0 && effect == 1) {
        wire_step(15, 2, 6, 0)->args[2] = 8;
        struct step *step = wire_step(15, 3, 14, 0); step->args[4] = 2;
        for (int i = 0; i < 9; ++i) step->args[5 + i] = value->items[2 + i % 3];
        return 2;
    }
    if (zone == 0 && (effect >= 3 && effect <= 6)) led = 5;
    int wire_effect = effect == 2 ? 3 : effect >= 3 && effect <= 5 ? 2 : effect == 6 ? 5 : effect == 7 ? 4 : effect;
    int size = effect == 1 || effect == 4 || effect == 6 ? 9 : effect == 5 ? 12 : 6;
    struct step *step = wire_step(15, 2, size, 0);
    step->args[0] = 1; step->args[1] = led; step->args[2] = wire_effect;
    if (effect == 1 || effect == 4 || effect == 5 || effect == 6) {
        step->args[5] = effect == 5 ? 2 : 1;
        if (effect == 4 || effect == 5) step->args[3] = effect == 5 ? 2 : 1;
        if (effect == 6) step->args[4] = value->items[2];
        for (int i = effect == 6 ? 3 : 2; i < value->count; ++i) step->args[6 + i - (effect == 6 ? 3 : 2)] = value->items[i];
    }
    if (effect == 7) { step->args[3] = 2; step->args[4] = 0x28; }
    return 1;
}
static void test_values(void)
{
    for (int kind = 0; kind < 8; ++kind) {
        for (int number = 0; number <= 65535; ++number) {
            struct razer_dock_setting_value value = sample(kind); value.items[kind == 1 ? 2 : 0] = number;
            bool valid = kind <= 1 ? number >= 100 && number <= 50000 : kind == 2 ? number <= 2 : kind <= 4 ? number <= 1 : number <= 255;
            assert((razer_dock_setting_validate(kind, &value) == 0) == valid);
            char text[256]; struct razer_dock_poll_target guard = {.token = {1, 2}, .serial = "AA123456"};
            size_t length = target_text(text, &guard, &value);
            struct razer_dock_setting_target output; memset(&output, 0xa5, sizeof(output));
            int result = razer_dock_parse_setting_target(kind, text, length, &output);
            assert((result == 0) == valid);
            if (!valid) assert(unchanged(&output, sizeof(output)));
            else assert(output.value.count == value.count && !memcmp(output.value.items, value.items, value.count * sizeof(u16)));
            ++cases;
        }
    }
    const char *bad[] = {"1:1:2:1:00e8:AA123456:", "1:1:2:1:00e8:AA123456:00", "1:1:2:1:00e8:AA123456:+1",
        "1:1:2:1:00e8:AA123456:1:0", "1:1:2:1:00e8:AA123456:65536", "1:1:2:1:00e8:AA123456:0\n\n"};
    for (size_t i = 0; i < ARRAY_SIZE(bad); ++i) {
        struct razer_dock_setting_target target;
        assert(razer_dock_parse_setting_target(RAZER_DOCK_SCROLL_MODE, bad[i], strlen(bad[i]), &target) < 0); ++cases;
    }
}
static void test_settings_wire(void)
{
    for (int kind = 0; kind < 8; ++kind) {
        setup(); struct razer_dock_setting_value value = sample(kind);
        verification(serial_a); setting_script(kind, &value, false); verification(serial_a);
        struct device_attribute attr = {.attr = {.name = setting_names[kind]}};
        char text[256], expected[256]; assert(razer_attr_read_mouse_setting(&f.hid[0].dev, &attr, text) > 0);
        struct razer_dock_snapshot current = snapshot();
        struct razer_dock_poll_target target = {.token = current.token}; strcpy(target.serial, serial_a);
        target_text(expected, &target, &value); assert(!strcmp(text, expected)); finish(11);
        setup(); target = seed(serial_a, 8000); verification(serial_a); setting_script(kind, &value, true);
        setting_script(kind, &value, false); verification(serial_a);
        size_t count = target_text(text, &target, &value);
        assert(razer_attr_write_mouse_setting(&f.hid[0].dev, &attr, text, count) == (ssize_t)count); finish(12);
    }
    for (int zone = 0; zone < 3; ++zone) {
        for (int effect = 0; effect < 8; ++effect) {
            if (zone == 0 && effect == 7) continue;
            setup(); struct razer_dock_poll_target target = seed(serial_a, 8000);
            struct razer_dock_setting_value value = light_sample(zone, effect);
            verification(serial_a); int reports = lighting_script(&value); verification(serial_a);
            struct device_attribute attr = {.attr = {.name = "mouse_lighting"}};
            char text[256]; size_t count = target_text(text, &target, &value);
            assert(razer_attr_write_mouse_setting(&f.hid[0].dev, &attr, text, count) == (ssize_t)count); finish(10 + reports);
        }
    }
    for (int count = 1; count <= 5; ++count) for (int active = 1; active <= count; ++active) {
        setup(); struct razer_dock_poll_target guard = seed(serial_a, 8000);
        struct razer_dock_setting_value value = sample(1); value.count = 2 + 2 * count; value.items[0] = active; value.items[1] = count;
        verification(serial_a); setting_script(1, &value, true); setting_script(1, &value, false); verification(serial_a);
        struct razer_dock_setting_target request = {.token = guard.token, .kind = RAZER_DOCK_DPI_STAGES, .value = value}; strcpy(request.serial, serial_a);
        assert(razer_dock_session_set_setting(&f.hid[0], &f.device.lock, f.device.dock, &request) == 0); finish(12);
    }
    for (int start = 0; start < 3; ++start) for (int end = start; end < 3; ++end) {
        setup(); struct razer_dock_poll_target target = seed(serial_a, 8000);
        struct razer_dock_setting_value value = {4 + 3 * (end - start + 1), {3, 9, start, end}};
        for (int i = 4; i < value.count; ++i) value.items[i] = i * 17;
        verification(serial_a); lighting_script(&value); verification(serial_a);
        struct razer_dock_setting_target request = {.token = target.token, .kind = RAZER_DOCK_LIGHTING, .value = value}; strcpy(request.serial, serial_a);
        assert(razer_dock_session_set_setting(&f.hid[0], &f.device.lock, f.device.dock, &request) == 0); finish(11);
    }
    setup(); struct razer_dock_poll_target target = seed(serial_a, 8000);
    struct razer_dock_setting_value custom = {2, {3, 8}};
    verification(serial_a); lighting_script(&custom); verification(serial_a);
    struct razer_dock_setting_target request = {.token = target.token, .kind = RAZER_DOCK_LIGHTING, .value = custom}; strcpy(request.serial, serial_a);
    assert(razer_dock_session_set_setting(&f.hid[0], &f.device.lock, f.device.dock, &request) == 0); finish(11);
}
static void test_settings_errors(void)
{
    for (int kind = 0; kind < 8; ++kind) for (int position = 5; position < 12; ++position) for (int fault = 0; fault < 3; ++fault) {
        setup(); struct razer_dock_poll_target guard = seed(serial_a, 8000); struct razer_dock_setting_value value = sample(kind);
        verification(serial_a); setting_script(kind, &value, true); setting_script(kind, &value, false); verification(serial_a);
        queued = position + 1;
        if (fault == 0) steps[position].recv_error = -ETIMEDOUT;
        if (fault == 1) steps[position].response.crc ^= 1;
        if (fault == 2) { steps[position].response.status = 1; steps[position].response.crc = checksum(&steps[position].response); }
        struct razer_dock_setting_target request = {.token = guard.token, .kind = kind, .value = value}; strcpy(request.serial, serial_a);
        assert(razer_dock_session_set_setting(&f.hid[0], &f.device.lock, f.device.dock, &request) == (fault == 0 ? -ETIMEDOUT : fault == 1 ? -EBADMSG : -EBUSY));
        assert(!snapshot().identity_valid); finish(position + 1);
    }
    for (int kind = 0; kind < 8; ++kind) {
        setup(); struct razer_dock_poll_target guard = seed(serial_a, 8000); struct razer_dock_setting_value value = sample(kind), different = value;
        if (kind <= 1) different.items[kind == 1 ? 2 : 0] = 49999;
        else different.items[0] = 0;
        verification(serial_a); setting_script(kind, &value, true); setting_script(kind, &different, false);
        struct razer_dock_setting_target request = {.token = guard.token, .kind = kind, .value = value}; strcpy(request.serial, serial_a);
        assert(razer_dock_session_set_setting(&f.hid[0], &f.device.lock, f.device.dock, &request) == -EIO);
        assert(!snapshot().identity_valid); finish(7);
    }
    for (int position = 5; position < 7; ++position) {
        setup(); struct razer_dock_poll_target guard = seed(serial_a, 8000); struct razer_dock_setting_value value = light_sample(0, 1);
        verification(serial_a); lighting_script(&value); queued = position + 1;
        steps[position].recv_error = -ETIMEDOUT;
        struct razer_dock_setting_target request = {.token = guard.token, .kind = RAZER_DOCK_LIGHTING, .value = value}; strcpy(request.serial, serial_a);
        assert(razer_dock_session_set_setting(&f.hid[0], &f.device.lock, f.device.dock, &request) == -ETIMEDOUT);
        assert(!snapshot().identity_valid); finish(position + 1); /* No next colour report/retry after an uncertain partial operation. */
    }
    for (int fault = 0; fault < 8; ++fault) {
        setup(); struct razer_dock_setting_value stages = sample(1);
        verification(serial_a); setting_script(1, &stages, false);
        struct razer_report *report = &steps[5].response;
        if (fault == 0) report->arguments[1] = 0;
        if (fault == 1) report->arguments[1] = 6;
        if (fault == 2) report->arguments[2] = 0;
        if (fault == 3) report->arguments[2] = 6;
        if (fault == 4) report->arguments[3] = 1;
        if (fault == 5) put16(&report->arguments[4], 99);
        if (fault == 6) put16(&report->arguments[6], 50001);
        if (fault == 7) report->data_size = 37;
        report->crc = checksum(report);
        struct razer_dock_snapshot identity; struct razer_dock_setting_value output;
        memset(&identity, 0xa5, sizeof(identity)); memset(&output, 0xa5, sizeof(output));
        assert(razer_dock_session_get_setting(&f.hid[0], &f.device.lock, f.device.dock, RAZER_DOCK_DPI_STAGES, &identity, &output) < 0);
        assert(unchanged(&identity, sizeof(identity)) && unchanged(&output, sizeof(output))); finish(6);
    }
}
static void test_settings_retire(void)
{
    for (int lighting = 0; lighting < 2; ++lighting) for (action = 0; action < 4; ++action) for (trigger = 1; trigger <= 12; ++trigger) {
        setup(); struct razer_dock_poll_target guard = seed(serial_a, 8000);
        struct razer_dock_setting_value value = lighting ? light_sample(0, 1) : sample(4);
        verification(serial_a);
        if (lighting) lighting_script(&value);
        else { setting_script(4, &value, true); setting_script(4, &value, false); }
        verification(serial_a); queued = trigger; after_reply = change_route;
        struct razer_dock_setting_target request = {.token = guard.token, .kind = lighting ? RAZER_DOCK_LIGHTING : RAZER_DOCK_SCROLL_SMART_REEL, .value = value}; strcpy(request.serial, serial_a);
        assert(razer_dock_session_set_setting(&f.hid[0], &f.device.lock, f.device.dock, &request) < 0);
        if (action == 3) assert(snapshot().identity_valid && !strcmp(snapshot().serial, serial_b));
        if (action == 0) assert(snapshot().link == RAZER_DOCK_LINK_DOWN);
        finish(trigger);
    }
}
static void test_settings_bounds(void)
{
    for (int kind = 0; kind < 8; ++kind) {
        setup(); struct razer_dock_setting_value value = sample(kind); setting_script(kind, &value, false);
        struct razer_report report = steps[0].response; queued = 0;
        for (int size = 0; size <= 81; ++size) {
            report.data_size = size; struct razer_dock_setting_value output; memset(&output, 0xa5, sizeof(output));
            int minimum = kind == 0 ? 5 : kind == 1 ? 38 : kind <= 4 ? 2 : 3;
            assert(razer_dock_setting_decode(kind, &report, &output) == (size >= minimum && size <= 80 ? 0 : -EMSGSIZE));
            if (size < minimum || size > 80) assert(unchanged(&output, sizeof(output)));
        }
        report.data_size = steps[0].response.data_size; report.arguments[0] = 0;
        struct razer_dock_setting_value output; memset(&output, 0xa5, sizeof(output));
        assert(razer_dock_setting_decode(kind, &report, &output) == -EPROTO && unchanged(&output, sizeof(output)));
        struct razer_dock_poll_target guard = seed(serial_a, 8000);
        struct razer_dock_setting_target request = {.token = guard.token, .kind = kind, .value = value}; strcpy(request.serial, serial_a);
        request.value.count = 17;
        assert(razer_dock_session_set_setting(&f.hid[0], &f.device.lock, f.device.dock, &request) == -EINVAL);
        request.value = value; ++request.token.generation;
        assert(razer_dock_session_set_setting(&f.hid[0], &f.device.lock, f.device.dock, &request) == -ESTALE);
        assert(snapshot().identity_valid); finish(0);
    }
    setup(); struct razer_dock_setting_value value; struct razer_dock_snapshot identity;
    assert(razer_dock_session_get_setting(&f.hid[0], &f.device.lock, f.device.dock, RAZER_DOCK_LIGHTING, &identity, &value) == -EOPNOTSUPP);
    assert(razer_attr_read_mouse_setting(&f.hid[0].dev, NULL, (char[256]){0}) == -EINVAL);
    struct razer_dock_setting_value bad[] = {{2, {99, 100}}, {4, {0, 1, 800, 800}}, {2, {0, 7}}, {7, {3, 9, 0, 3, 1, 2, 3}},
        {5, {0, 1, 256, 2, 3}}, {3, {1, 7, 3}}, {2, {3, 0}}, {6, {2, 6, 0, 1, 2, 3}}};
    for (size_t i = 0; i < ARRAY_SIZE(bad); ++i)
        assert(razer_dock_setting_validate(i == 0 ? RAZER_DOCK_DPI : i == 1 ? RAZER_DOCK_DPI_STAGES : RAZER_DOCK_LIGHTING, &bad[i]) < 0);
    finish(0);
}
"""

_support, _marker, _main = session_harness.HARNESS.partition('\nint main(')
assert _marker
_main = _main.replace('if (!strcmp(argv[1], "parser"))', '''if (!strcmp(argv[1], "values")) test_values();
    else if (!strcmp(argv[1], "wire")) test_settings_wire();
    else if (!strcmp(argv[1], "errors")) test_settings_errors();
    else if (!strcmp(argv[1], "retire")) test_settings_retire();
    else if (!strcmp(argv[1], "bounds")) test_settings_bounds();
    else if (!strcmp(argv[1], "parser"))''')


class DockSettingsTest(unittest.TestCase):
    harness = _support + EXTRA + _marker + _main.replace('fake dock session %s', 'fake dock settings %s')
    suites = ('values', 'wire', 'errors', 'retire', 'bounds')
    run_harness = session_harness.DockSessionTest.run_harness

    def test_settings_with_gcc(self):
        self.run_harness('cc')

    def test_settings_with_clang(self):
        self.run_harness('clang')
