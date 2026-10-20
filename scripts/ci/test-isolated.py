#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Run explicit unittest modules (or all source tests) without host D-Bus services."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from xml.sax.saxutils import escape


ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('modules', nargs='*')
    parser.add_argument('--inside-private-bus', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside_private_bus:
        if os.environ.get('OPENRAZER_FAKE_TEST_BUS') != '1':
            parser.error('Missing private-bus environment')
        modules = args.modules or [
            str(path.relative_to(ROOT).with_suffix('')).replace(os.sep, '.')
            for directory in ('daemon/tests', 'pylib/tests', 'pylib/tests/integration_tests')
            for path in sorted((ROOT / directory).glob('test_*.py'))
        ]
        result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromNames(modules))
        if result.skipped:
            print('Required source tests skipped:', result.skipped, file=sys.stderr)
        return int(not result.wasSuccessful() or bool(result.skipped) or result.testsRun == 0)

    with tempfile.TemporaryDirectory(prefix='openrazer-tests-') as temporary:
        root = Path(temporary)
        config = root / 'bus.conf'
        config.write_text('''<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=''' + escape(temporary) + '''</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow own="*"/>
    <allow send_destination="*"/>
    <allow receive_sender="*"/>
  </policy>
</busconfig>
''')
        # Deliberately omit service directories; installed daemons cannot activate.
        env = {**os.environ, 'HOME': temporary, 'TMPDIR': temporary,
               'XDG_CONFIG_HOME': temporary + '/config', 'XDG_CACHE_HOME': temporary + '/cache',
               'XDG_DATA_HOME': temporary + '/data', 'XDG_RUNTIME_DIR': temporary,
               'DBUS_SYSTEM_BUS_ADDRESS': 'unix:path=' + temporary + '/no-system-bus',
               'PYTHONPATH': os.pathsep.join(str(path) for path in (ROOT, ROOT / 'daemon', ROOT / 'pylib')),
               'PYTHONDONTWRITEBYTECODE': '1', 'OPENRAZER_FAKE_TEST_BUS': '1'}
        command = ['dbus-run-session', '--config-file', str(config), '--', sys.executable,
                   str(Path(__file__).resolve()), '--inside-private-bus', *args.modules]
        return subprocess.run(command, cwd=ROOT, env=env).returncode


if __name__ == '__main__':
    raise SystemExit(main())
