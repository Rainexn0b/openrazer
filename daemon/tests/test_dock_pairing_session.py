# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual guarded initial-pair/verify/reconcile sessions, fake USB and boot clock."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from daemon.tests.dock_pairing_session_harness import SCENARIOS
from daemon.tests import test_dock_session as base


class DockPairingSessionTest(unittest.TestCase):
    extra_sources = ()
    extra_stubs = ''
    extra_scenarios = ''
    extra_run = ''

    def run_harness(self, compiler_name):
        compiler = shutil.which(compiler_name)
        self.assertIsNotNone(compiler, compiler_name + ' is required')
        driver = Path(__file__).resolve().parents[2] / 'driver'
        common = (driver / 'razercommon.h').read_text()
        types = common[common.index('struct razer_rgb'):common.index('struct razer_argb_report')]
        definitions = '\n'.join(re.findall(r'^#define (?:USB_VENDOR_ID_RAZER|RAZER_CMD_\w+|VARSTORE|ZERO_LED|BACKLIGHT_LED|SCROLL_WHEEL_LED|LOGO_LED)[^\n]+', common, re.M))
        accessory = (driver / 'razeraccessory_driver.h').read_text()
        definitions += '\n' + re.search(r'^#define USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO[^\n]+', accessory, re.M).group()
        definitions += '\n' + re.search(r'^#define RAZER_ACCESSORY_MAX_ATTRIBUTES[^\n]+', accessory, re.M).group()
        definitions += '\n' + '\n'.join(re.findall(r'^extern struct device_attribute dev_attr_pairing_\w+;', accessory, re.M))
        private = re.search(r'struct razer_accessory_device \{.*?^\};', accessory, re.M | re.S).group()
        headers = '\n'.join(re.sub(r'^#include[^\n]+', '', (driver / name).read_text(), flags=re.M)
                            for name in ('razeraccessory_dock.h', 'razeraccessory_dock_state.h', 'razeraccessory_dock_settings.h',
                                         'razeraccessory_dock_session.h', 'razeraccessory_dock_pairing.h'))
        names = {
            'razercommon.c': ['razer_send_control_msg', 'razer_get_usb_response', 'razer_calculate_crc', 'get_razer_report', 'razer_report_matches'],
            'razerchromacommon.c': ['razer_chroma_standard_get_serial', 'razer_chroma_misc_get_polling_rate', 'razer_chroma_misc_get_polling_rate2',
                                    'razer_chroma_misc_set_polling_rate', 'razer_chroma_misc_set_polling_rate2',
                                    'razer_chroma_misc_set_hyperpolling_wireless_dongle_pair_step1', 'razer_chroma_misc_set_hyperpolling_wireless_dongle_pair_step2'],
        }
        # Retain the complete settings core used by the existing session harness.
        settings = (driver / 'razeraccessory_dock_settings.c').read_text()
        names['razerchromacommon.c'] += sorted(set(re.findall(r'\b(razer_(?:chroma_\w+|naga_trinity_effect_static))\(', settings)))
        names['razerchromacommon.c'] += ['razer_chroma_extended_matrix_effect_base']
        helpers = []
        for filename, functions in names.items():
            text = (driver / filename).read_text()
            # Definition order matters for the common matrix-effect base.
            matches = []
            for name in set(functions):
                match = re.search(r'^[^\n]+\b' + name + r'\([^\n]*\n\{.*?^\}', text, re.M | re.S)
                self.assertIsNotNone(match, name)
                matches.append(match)
            helpers += [match.group() for match in sorted(matches, key=lambda match: match.start())]
        core = '\n'.join(re.sub(r'^#include[^\n]+', '', (driver / name).read_text(), flags=re.M)
                         for name in ('razeraccessory_dock.c', 'razeraccessory_dock_state.c', 'razeraccessory_dock_settings.c',
                                      'razeraccessory_dock_session.c', 'razeraccessory_dock_pairing.c', 'razeraccessory_dock_pairing_session.c', *self.extra_sources))
        source = (driver / 'razeraccessory_driver.c').read_text()
        readers = []
        for name in ('razer_accessory_dock_ready', 'razer_attr_read_mouse_identity', 'razer_attr_read_mouse_poll_rate', 'razer_attr_write_mouse_poll_rate',
                     'razer_accessory_setting_kind', 'razer_attr_read_mouse_setting', 'razer_attr_write_mouse_setting'):
            readers.append(re.search(r'^static [^\n]+\b' + name + r'\([^\n]*\n\{.*?^\}', source, re.M | re.S).group())
        io = base.IO.replace('steps[32]', 'steps[128]')
        original_sleep = re.search(r'static void fsleep\([^\n]+', io).group()
        io = io.replace(original_sleep, 'static void fsleep(ulong wait) { assert(held && !spin_depth); fake_boot_ms += wait / 1000; if (wait == 31000) ++waits; else assert(wait == 30000); }')
        clock = 'static u64 fake_boot_ms = 1000; static u64 ktime_get_boottime_ns(void) { return fake_boot_ms * 1000000; }'
        harness = base.HARNESS.replace('int main(int argc, char **argv)', SCENARIOS + self.extra_scenarios + '\nint main(int argc, char **argv)')
        harness = harness.replace('else assert(!"Unknown harness suite");',
                                  'else if (!strcmp(argv[1], "pairing")) { test_pairing_success(); test_pairing_rejections(); test_pairing_uncertainty(); test_pairing_source_fences(); ' + self.extra_run + ' } else assert(!"Unknown harness suite");')
        unit = '\n'.join((base.STUBS, definitions, types, headers, private, clock, io, self.extra_stubs, *helpers, core, *readers, harness))
        with tempfile.TemporaryDirectory(prefix='openrazer-pairing-session-', dir='/tmp/opencode') as temporary:
            executable = Path(temporary) / 'pairing-session'
            compiled = subprocess.run([compiler, '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                                       '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-ftrivial-auto-var-init=pattern', '-pthread',
                                       '-x', 'c', '-', '-o', str(executable)], input=unit, text=True, capture_output=True, timeout=60)
            self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
            for suite in ('pairing', *base.DockSessionTest.suites):
                with self.subTest(suite=suite):
                    result = subprocess.run([str(executable), suite], capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    print(compiler_name + ': ' + result.stdout.strip())

    def test_gcc_pairing_and_verified_sessions(self):
        self.run_harness('cc')

    def test_clang_pairing_and_verified_sessions(self):
        self.run_harness('clang')
