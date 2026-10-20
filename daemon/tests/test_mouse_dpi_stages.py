# SPDX-License-Identifier: GPL-2.0-or-later

"""Compile real DPI-stage decoding with fake USB responses, never device I/O."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

#define VARSTORE 1
#define dev_warn(...) ((void)0)
#define RAZER_MOUSE_MAX_DPI_STAGES 5
struct razer_report {
    unsigned char data_size;
    unsigned char arguments[80];
    union { unsigned char id; } transaction_id;
};
struct razer_mouse_device { unsigned short usb_pid; };
struct device { struct razer_mouse_device *private; };
struct device_attribute { int unused; };
static struct razer_report response_fixture;
static int send_error;
static void *dev_get_drvdata(struct device *dev) { return dev->private; }
static struct razer_report razer_chroma_misc_get_dpi_stages(unsigned char store)
{
    assert(store == VARSTORE);
    return (struct razer_report){0};
}
static int razer_send_payload(struct razer_mouse_device *device,
                              struct razer_report *request, struct razer_report *response)
{
    *response = response_fixture;
    return send_error;
}
"""

HARNESS = r"""
static void check_report(struct device *device, unsigned char payload_size,
                         unsigned char stage_count, unsigned char active)
{
    unsigned char output[64], expected[64];
    unsigned int stages = stage_count > 5 ? 5 : stage_count;
    ssize_t expected_count = 1 + 4 * stages;
    memset(output, 0xA5, sizeof(output));
    memset(expected, 0xA5, sizeof(expected));
    response_fixture.data_size = payload_size;
    for (size_t i = 0; i < sizeof(response_fixture.arguments); ++i)
        response_fixture.arguments[i] = (unsigned char)(i + 17);
    response_fixture.arguments[0] = VARSTORE;
    response_fixture.arguments[1] = active;
    response_fixture.arguments[2] = stage_count;

    if (payload_size < 3 || payload_size > sizeof(response_fixture.arguments) ||
        (stages && 4 + (stages - 1) * 7 + 4 > payload_size)) {
        expected_count = -EIO;
    } else {
        expected[0] = active;
        for (unsigned int i = 0; i < stages; ++i)
            memcpy(expected + 1 + i * 4, response_fixture.arguments + 4 + i * 7, 4);
    }

    ssize_t actual = razer_attr_read_dpi_stages(device, NULL, (char *)output);
    if (actual != expected_count) {
        fprintf(stderr, "size=%u stages=%u active=%u: expected %zd, got %zd\n",
                payload_size, stage_count, active, expected_count, actual);
        exit(EXIT_FAILURE);
    }
    /* No partial output on error; no header/padding/extra-stage bytes on success. */
    assert(memcmp(output, expected, sizeof(output)) == 0);
}

int main(void)
{
    struct razer_mouse_device mouse = { .usb_pid = USB_DEVICE_ID_RAZER_NAGA_V3_PRO_WIRELESS };
    struct device device = { .private = &mouse };
    const unsigned char active_values[] = {0, 1, 5, 255};
    for (unsigned int size = 0; size <= 255; ++size)
        for (unsigned int stages = 0; stages <= 255; ++stages)
            for (size_t i = 0; i < sizeof(active_values); ++i)
                check_report(&device, size, stages, active_values[i]);

    /* The wrapper must preserve real transport failures and reject unknown models. */
    char output[64];
    memset(output, 0xA5, sizeof(output));
    send_error = -ETIMEDOUT;
    assert(razer_attr_read_dpi_stages(&device, NULL, output) == -ETIMEDOUT);
    send_error = 0;
    mouse.usb_pid = 0xFFFF;
    assert(razer_attr_read_dpi_stages(&device, NULL, output) == -EINVAL);
    for (size_t i = 0; i < sizeof(output); ++i)
        assert((unsigned char)output[i] == 0xA5);
    puts("262144 DPI-stage response cases and transport error cases passed");
    return 0;
}
"""


class MouseDpiStagesTest(unittest.TestCase):
    def run_decoder_harness(self, compiler_name):
        compiler = shutil.which(compiler_name)
        if compiler is None:
            self.skipTest(compiler_name + ' is required for the DPI-stage regression')
        driver = Path(__file__).resolve().parents[2] / 'driver'
        source = (driver / 'razermouse_driver.c').read_text()
        common = (driver / 'razercommon.c').read_text()
        header = (driver / 'razermouse_driver.h').read_text()
        handler = re.search(r'static ssize_t razer_attr_read_dpi_stages\([^\n]*\n\{.*?\n\}', source, re.S)
        self.assertIsNotNone(handler)
        helper = re.search(r'ssize_t razer_parse_dpi_stages\([^\n]*\n\{.*?\n\}', common, re.S)
        pids = '\n'.join(re.findall(r'^#define USB_DEVICE_ID_RAZER_[^\n]+', header, re.M))
        translation_unit = '\n'.join((STUBS, pids, helper.group() if helper else '', handler.group(), HARNESS))
        with tempfile.TemporaryDirectory(prefix='openrazer-dpi-stages-') as temporary:
            executable = Path(temporary) / 'dpi-stages'
            result = subprocess.run(
                [compiler, '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                 '-Wno-unused-parameter', '-fsanitize=address,undefined',
                 '-fno-sanitize-recover=all', '-x', 'c', '-', '-o', str(executable)],
                input=translation_unit, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('262144 DPI-stage response cases', result.stdout)

    def test_decoder_with_gcc(self):
        self.run_decoder_harness('cc')

    def test_decoder_with_clang(self):
        self.run_decoder_harness('clang')


if __name__ == '__main__':
    unittest.main()
