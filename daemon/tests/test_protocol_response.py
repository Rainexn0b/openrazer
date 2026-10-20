# SPDX-License-Identifier: GPL-2.0-or-later

"""Exercise common correlation and both real legacy send loops without USB I/O."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define __must_check
#define ENOTSUPP 524
#define hid_dbg(...) ((void)0)
#define WARN_ONCE(...) ((void)0)
struct hid_device { int unused; };
struct razer_report {
    unsigned char status, transaction_id, data_size, command_class, crc;
    uint16_t remaining_packets;
    union { unsigned char id; } command_id;
    unsigned char arguments[80];
};
struct razer_mouse_device { struct hid_device *hdev; int lock; };
struct razer_accessory_device { struct hid_device *hdev; int lock; };
static unsigned char status;
static int transport_error, mismatch, calls, sleeps, locked;
static void mutex_lock(int *lock) { assert(!locked); locked = 1; }
static void mutex_unlock(int *lock) { assert(locked); locked = 0; }
static void fsleep(int duration) { assert(duration == 10000 && !locked); ++sleeps; }
static unsigned char razer_calculate_crc(struct razer_report *report) { return 0xAB; }
static void print_erroneous_report(struct hid_device *device, struct razer_report *report, const char *message) {}
static int razer_get_report(struct hid_device *device, struct razer_report *request, struct razer_report *response)
{
    assert(locked && request->crc == 0xAB);
    ++calls;
    *response = *request;
    response->status = status;
    if (mismatch) response->command_class ^= 1;
    return transport_error;
}
"""

HARNESS = r"""
static void check_sender(unsigned char result_status, int io_error, int bad_command, int expected, int attempts)
{
    struct razer_report request = {0}, response = {0};
    status = result_status;
    transport_error = io_error;
    mismatch = bad_command;
    calls = sleeps = locked = 0;
    struct razer_mouse_device mouse = {0};
    assert(mouse_send_payload(&mouse, &request, &response) == expected);
    assert(!locked && calls == attempts && sleeps == (expected ? attempts : 0));
    calls = sleeps = 0;
    struct razer_accessory_device accessory = {0};
    assert(accessory_send_payload(&accessory, &request, &response) == expected);
    assert(!locked && calls == attempts && sleeps == (expected ? attempts : 0));
}

int main(void)
{
    struct razer_report request = {0}, response = {0};
    assert(razer_report_matches(&request, &response));
    for (unsigned int i = 1; i <= UINT16_MAX; ++i) {
        response.remaining_packets = i;
        assert(!razer_report_matches(&request, &response));
        request.remaining_packets = i;
        assert(razer_report_matches(&request, &response));
    }
    for (unsigned int i = 1; i <= UINT8_MAX; ++i) {
        response.command_class = i;
        assert(!razer_report_matches(&request, &response));
        request.command_class = i;
        assert(razer_report_matches(&request, &response));
        response.command_id.id = i;
        assert(!razer_report_matches(&request, &response));
        request.command_id.id = i;
        assert(razer_report_matches(&request, &response));
        /* Legacy correlation deliberately does not reinterpret these fields. */
        response.transaction_id = response.data_size = response.status = i;
        assert(razer_report_matches(&request, &response));
    }
    for (unsigned int i = 0; i <= UINT8_MAX; ++i) {
        int expected = -EIO;
        if (i == RAZER_CMD_SUCCESSFUL || i == RAZER_CMD_BUSY) expected = 0;
        if (i == RAZER_CMD_FAILURE) expected = -EINVAL;
        if (i == RAZER_CMD_NOT_SUPPORTED) expected = -ENOTSUPP;
        if (i == RAZER_CMD_TIMEOUT) expected = -ETIMEDOUT;
        check_sender(i, 0, 0, expected, expected ? 5 : 1);
        check_sender(i, -EPIPE, 0, -EPIPE, 5);
        check_sender(i, 0, 1, -EINVAL, 5);
    }
    puts("legacy mouse/accessory correlation and retry policies preserved");
    return 0;
}
"""


class ProtocolResponseTest(unittest.TestCase):
    def check_protocol(self, compiler_name):
        compiler = shutil.which(compiler_name)
        if compiler is None:
            self.skipTest(compiler_name + ' is required for protocol regression')
        driver = Path(__file__).resolve().parents[2] / 'driver'
        common = (driver / 'razercommon.c').read_text()
        helper = re.search(r'bool razer_report_matches\([^\n]*\n\{.*?\n\}', common, re.S).group()
        constants = '\n'.join(re.findall(r'^#define RAZER_CMD_[^\n]+', (driver / 'razercommon.h').read_text(), re.M))
        senders = []
        for name in ('mouse', 'accessory'):
            source = (driver / ('razer' + name + '_driver.c')).read_text()
            function = re.search(r'static int __must_check razer_send_payload\([^\n]*\n\{.*?\n\}', source, re.S).group()
            senders.append(function.replace('razer_send_payload', name + '_send_payload', 1))
        with tempfile.TemporaryDirectory(prefix='razer-protocol-') as temporary:
            executable = Path(temporary) / 'protocol'
            unit = '\n'.join([STUBS, constants, helper, *senders, HARNESS])
            result = subprocess.run([compiler, '-std=gnu11', '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                                     '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-x', 'c', '-', '-o', str(executable)],
                                    input=unit, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('retry policies preserved', result.stdout)

    def test_gcc(self):
        self.check_protocol('cc')

    def test_clang(self):
        self.check_protocol('clang')
