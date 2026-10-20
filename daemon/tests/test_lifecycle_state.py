# SPDX-License-Identifier: GPL-2.0-or-later

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import unittest

from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle, allocate_unknown_serial


class LifecycleStateTest(unittest.TestCase):
    def test_clean_failed_attempt_can_observe_a_new_serial_on_retry(self):
        state = DeviceLifecycle()
        epoch = state.observe(SimpleNamespace(sys_name='id', sys_path='/fake'))
        collection = DeviceCollection()
        state.reserve_serial(epoch, 'OLD', collection)
        state.release_claim(epoch)
        state.reserve_serial(epoch, 'NEW', collection)
        self.assertEqual(state.claims, {'NEW': epoch})

    def test_parallel_generated_serial_allocation_is_unique(self):
        counter = {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            allocated = list(pool.map(lambda _: allocate_unknown_serial(counter, (0x1532, 0x0013)), range(256)))
        self.assertEqual(sorted(allocated), list(range(256)))
        self.assertEqual(counter, {(0x1532, 0x0013): 256})
