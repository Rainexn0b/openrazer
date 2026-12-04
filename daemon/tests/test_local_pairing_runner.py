# SPDX-License-Identifier: GPL-2.0-or-later

import os
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from openrazer_daemon.local_pairing_runner import LocalPairingRunner, _terminal_handoff, main
from openrazer_daemon.misc.local_pairing_config import LocalPairingOptions


MODULE = 'openrazer_daemon.local_pairing_runner'
ADDRESS = 'unix:path=/not-a-real-pairing-bus'


class EndFakeLoop(BaseException):
    pass


class LocalPairingRunnerTest(unittest.TestCase):
    def setUp(self):
        self.options = SimpleNamespace(preflight=Mock(), address=ADDRESS)
        self.registration = SimpleNamespace(current=Mock(return_value=True), serial='DOCK123')
        self.bus = SimpleNamespace(get_is_connected=Mock(return_value=True), get_unique_name=Mock(return_value=':1.2'))
        self.worker = Mock(is_alive=Mock(return_value=False))
        self.process = SimpleNamespace(worker=self.worker, ready=threading.Event(), done=threading.Event(),
                                       failed=False, quarantined=False, request_stop=Mock(), join=Mock(),
                                       start=Mock(), daemon=SimpleNamespace(registration=self.registration),
                                       publication=SimpleNamespace(bus=self.bus))
        self.factory = Mock(return_value=self.process)
        self.handoff = Mock()
        self.runner = LocalPairingRunner(self.options, process_factory=self.factory, handoff=self.handoff)
        self.leases = SimpleNamespace(claim=Mock(), close=Mock(), cleanup_failed=False)
        self.loop = SimpleNamespace(run=Mock(side_effect=self.pump), quit=Mock())
        self.loop_factory = self.use_patch(MODULE + '.GLib.MainLoop', return_value=self.loop)
        self.use_patch(MODULE + '.GLib.timeout_add', side_effect=self.timeout)
        self.use_patch(MODULE + '.LocalDockSignals', return_value=self.leases)
        with_env = patch.dict(os.environ, clear=True)
        with_env.start()
        self.addCleanup(with_env.stop)

    def use_patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def timeout(self, _interval, callback):
        self.pulse = callback
        return 1

    def pump(self):
        self.pulse()
        if not self.runner.closed:
            raise EndFakeLoop

    def test_optins_and_private_parameters_are_explicit(self):
        flags = ['--candidate', '--pairing', '--address', ADDRESS, '--config', '/fake/pairing.conf', '--access-group', 'device-access']
        start = self.use_patch(MODULE + '.LocalPairingRunner', return_value=Mock(run=Mock(return_value=0)))
        self.use_patch('sys.stderr')
        for key in ('--candidate', '--pairing', '--address', '--config', '--access-group'):
            index = flags.index(key)
            size = 1 if index < 2 else 2
            with self.subTest(key=key), self.assertRaises(SystemExit) as error:
                main(flags[:index] + flags[index + size:])
            self.assertEqual(error.exception.code, 2)
        start.assert_not_called()
        self.assertEqual(main(flags), 0)
        start.assert_called_once_with(LocalPairingOptions(ADDRESS, '/fake/pairing.conf', 'device-access', True, True))

    def test_root_and_invalid_bus_refused_before_glib_or_worker(self):
        self.runner.options = LocalPairingOptions(ADDRESS, '/fake/pairing.conf', 'device-access', True, True)
        with patch('os.getuid', return_value=0), self.assertRaises(ValueError):
            self.runner.run()
        self.loop_factory.assert_not_called()
        self.factory.assert_not_called()
        other = LocalPairingRunner(SimpleNamespace(preflight=Mock(), address=ADDRESS + ';tcp:host=example'), process_factory=self.factory, handoff=self.handoff)
        with self.assertRaises(ValueError):
            other.run()
        self.loop_factory.assert_not_called()
        self.factory.assert_not_called()

    def test_default_handoff_refuses_redirect_before_initialization(self):
        runner = LocalPairingRunner(self.options, process_factory=self.factory)
        with patch('sys.stdout.isatty', return_value=False), self.assertRaises(RuntimeError):
            runner.run()
        self.factory.assert_not_called()
        self.loop_factory.assert_not_called()

    def test_default_handoff_prints_only_to_operator_terminal(self):
        terminal = Mock()
        with patch('sys.stdout', terminal):
            terminal.isatty.return_value = False
            with self.assertRaises(RuntimeError):
                _terminal_handoff(':1.2', 'DOCK123')
            terminal.write.assert_not_called()
            terminal.isatty.return_value = True
            _terminal_handoff(':1.2', 'DOCK123')
        self.assertEqual(''.join(call.args[0] for call in terminal.write.call_args_list),
                         'Producer owner: :1.2\nDock serial: DOCK123\n')
        terminal.flush.assert_called_once()

    def test_stop_during_signal_claim_does_not_allocate_process(self):
        self.leases.claim.side_effect = self.runner.request_stop
        self.assertEqual(self.runner.run(), 0)
        self.factory.assert_not_called()
        self.leases.close.assert_called_once()

    def test_stop_delivery_waits_for_pulse_and_join_proof(self):
        def pump():
            self.process.ready.set()
            self.assertTrue(self.pulse())
            self.assertTrue(self.pulse())
            self.handoff.assert_called_once_with(':1.2', 'DOCK123')
            self.runner.request_stop()
            self.runner.request_stop()
            self.process.request_stop.assert_not_called()
            self.process.done.set()
            self.worker.is_alive.return_value = True
            self.assertTrue(self.pulse())
            self.process.request_stop.assert_called_once()
            self.process.join.assert_not_called()
            self.leases.close.assert_not_called()
            self.worker.is_alive.return_value = False
            self.assertFalse(self.pulse())
        self.loop.run.side_effect = pump
        self.process.join.side_effect = self.leases.close.assert_not_called
        self.assertEqual(self.runner.run(), 0)
        self.process.join.assert_called_once()
        self.leases.close.assert_called_once()

    def test_retired_ready_registration_never_provides_new_handoff(self):
        def pump():
            self.registration.current.return_value = False
            self.process.ready.set()
            self.assertTrue(self.pulse())
            self.process.done.set()
            self.assertFalse(self.pulse())
        self.loop.run.side_effect = pump
        self.assertEqual(self.runner.run(), 0)
        self.handoff.assert_not_called()
        self.bus.get_unique_name.assert_not_called()

    def test_failed_handoff_stops_once_and_joins_with_failure(self):
        def pump():
            self.process.ready.set()
            self.assertTrue(self.pulse())
            self.process.done.set()
            self.assertFalse(self.pulse())
        self.loop.run.side_effect = pump
        self.handoff.side_effect = OSError('PRIVATE')
        with self.assertLogs(MODULE, 'ERROR') as log:
            self.assertEqual(self.runner.run(), 1)
        self.assertNotIn('PRIVATE', str(log.output))
        self.process.request_stop.assert_called_once()
        self.process.join.assert_called_once()

    def test_uncertain_native_start_cannot_exit_or_release_leases(self):
        def start():
            self.process.quarantined = True
            self.process.done.set()
            raise RuntimeError('PRIVATE')
        self.process.start.side_effect = start
        with self.assertLogs(MODULE, 'ERROR'), self.assertRaises(EndFakeLoop):
            self.runner.run()
        self.assertTrue(self.runner.quarantined)
        self.assertIs(self.runner.process, self.process)
        self.handoff.assert_not_called()
        self.process.request_stop.assert_called_once()
        self.process.join.assert_not_called()
        self.leases.close.assert_not_called()

    def test_worker_join_failure_retains_owner_and_signal_leases(self):
        self.process.done.set()
        self.process.join.side_effect = OSError('Private synthetic failure')
        with self.assertLogs(MODULE, 'ERROR'), self.assertRaises(EndFakeLoop):
            self.runner.run()
        self.assertTrue(self.runner.quarantined)
        self.assertTrue(self.pulse())
        self.process.join.assert_called_once()
        self.leases.close.assert_not_called()

    def test_unexpected_glib_exit_reenters_loop_with_admission_retired(self):
        self.loop.run.side_effect = [None, EndFakeLoop]
        with self.assertLogs(MODULE, 'ERROR'), self.assertRaises(EndFakeLoop):
            self.runner.run()
        self.assertTrue(self.runner.quarantined)
        self.assertTrue(self.pulse())
        self.process.request_stop.assert_called_once()
        self.leases.close.assert_not_called()
