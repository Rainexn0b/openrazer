# SPDX-License-Identifier: GPL-2.0-or-later

"""Compile actual framing, strict transport and pairing primitives with fake USB."""

from pathlib import Path
import json
import re
import shutil
import subprocess
import tempfile
import unittest

from daemon.tests.dock_pairing_protocol_harness import HARNESS
from daemon.tests.test_dock_protocol import STUBS, FAKES, HARNESS as BASE


class DockPairingProtocolTest(unittest.TestCase):
    def run_harness(self, compiler_name):
        compiler = shutil.which(compiler_name)
        self.assertIsNotNone(compiler, compiler_name + ' is required for pairing tests')
        driver = Path(__file__).resolve().parents[2] / 'driver'
        common = (driver / 'razercommon.h').read_text()
        types = common[common.index('union transaction_id_union'):common.index('struct razer_argb_report')]
        definitions = '\n'.join(re.findall(r'^#define (?:USB_VENDOR_ID_RAZER|RAZER_CMD_\w+)[^\n]+', common, re.M))
        accessory = (driver / 'razeraccessory_driver.h').read_text()
        definitions += '\n' + re.search(r'^#define USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO[^\n]+', accessory, re.M).group()
        headers = '\n'.join(re.sub(r'^#include[^\n]+', '', (driver / name).read_text(), flags=re.M)
                            for name in ('razeraccessory_dock.h', 'razeraccessory_dock_state.h', 'razeraccessory_dock_pairing.h'))
        helpers = []
        for filename, names in (
            ('razercommon.c', ('razer_send_control_msg', 'razer_get_usb_response', 'razer_calculate_crc', 'get_razer_report', 'razer_report_matches')),
            ('razerchromacommon.c', ('razer_chroma_misc_get_polling_rate', 'razer_chroma_misc_get_polling_rate2',
                                     'razer_chroma_misc_set_polling_rate', 'razer_chroma_misc_set_polling_rate2', 'razer_chroma_standard_get_serial',
                                     'razer_chroma_misc_set_hyperpolling_wireless_dongle_pair_step1', 'razer_chroma_misc_set_hyperpolling_wireless_dongle_pair_step2')),
        ):
            text = (driver / filename).read_text()
            for name in names:
                match = re.search(r'^[^\n]+\b' + name + r'\([^\n]*\n\{.*?^\}', text, re.M | re.S)
                self.assertIsNotNone(match, name)
                helpers.append(match.group())
        core = '\n'.join(re.sub(r'^#include[^\n]+', '', (driver / name).read_text(), flags=re.M)
                         for name in ('razeraccessory_dock.c', 'razeraccessory_dock_pairing.c'))
        support = BASE[:BASE.index('static void test_reply_validation')]
        fixture = json.loads((Path(__file__).parent / 'fixtures/dock_pairing_protocol.json').read_text())
        self.assertEqual(fixture['schema_version'], 1)
        assertions = []
        for entry in fixture['announcements']:
            data = bytes.fromhex(entry['hex'])
            self.assertEqual(len(data), 16)
            values = ','.join(str(value) for value in data)
            assertions.append('{ u8 data[16] = {' + values + '}; struct razer_dock_nearby result; '
                              'assert(razer_dock_decode_nearby(data, 16, &result) == 1); '
                              'assert(result.complete == ' + str(int(entry['complete'])) + ' && result.count == ' + str(len(entry['pids'])) + ');')
            assertions += ['assert(result.pids[' + str(i) + '] == ' + str(pid) + ');' for i, pid in enumerate(entry['pids'])]
            assertions.append('}')
        harness = HARNESS.replace('test_nearby();', '\n'.join(assertions) + '\ntest_nearby();')
        unit = '\n'.join((STUBS, 'typedef uint64_t u64;\n#define U64_MAX UINT64_MAX', definitions, types, headers, FAKES, *helpers, core, support, harness))
        with tempfile.TemporaryDirectory(prefix='openrazer-pairing-', dir='/tmp/opencode') as directory:
            executable = Path(directory) / 'pairing-protocol'
            result = subprocess.run([compiler, '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                                     '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-ftrivial-auto-var-init=pattern', '-pthread',
                                     '-x', 'c', '-', '-o', str(executable)], input=unit, text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            result = subprocess.run([str(executable)], text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertRegex(result.stdout, r'\d+ fake dock pairing protocol cases passed')
            print(compiler_name + ': ' + result.stdout.strip())

    def test_gcc_pairing_protocol(self):
        self.run_harness('cc')

    def test_clang_pairing_protocol(self):
        self.run_harness('clang')
