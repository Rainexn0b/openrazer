#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-or-later

import time
import unittest
import openrazer.client

from pylib.tests.integration_tests._fake_daemon import FakeDaemonTestCase


class DeviceManagerTest(FakeDaemonTestCase):
    _bw_serial = 'IO0000000000001'
    _wheel_serial = 'IO0000000000002'
    DEVICES = (('razerblackwidowchroma', _bw_serial), ('razerblackwidowv4x', _wheel_serial))

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._bw_chroma = cls._fakes[cls._bw_serial]
        cls._bw_v4x = cls._fakes[cls._wheel_serial]
        cls._startup_device_mode = cls._bw_chroma.get('device_mode', binary=True)

    def setUp(self):
        self._bw_chroma.create_endpoints()
        self._bw_v4x.create_endpoints()
        self.device_manager = openrazer.client.DeviceManager()
        self.device = next(device for device in self.device_manager.devices if device.serial == self._bw_serial)
        self.wheel_device = next(device for device in self.device_manager.devices if device.serial == self._wheel_serial)

    def tearDown(self):
        self.check_daemon_log()

    def test_device_list(self):
        self.assertCountEqual([device.serial for device in self.device_manager.devices], [self._bw_serial, self._wheel_serial])

    def test_serial(self):
        device = self.device

        self.assertEqual(device.serial, self._bw_chroma.get('device_serial'))

    def test_name(self):
        device = self.device

        self.assertEqual(device.name, self._bw_chroma.get('device_type'))

    def test_type(self):
        device = self.device

        self.assertEqual(device.type, 'keyboard')

    def test_fw_version(self):
        device = self.device

        self.assertEqual(device.firmware_version, self._bw_chroma.get('firmware_version'))

    def test_brightness(self):
        device = self.device

        # Test 100%
        device.brightness = 100.0

        self.assertEqual('255', self._bw_chroma.get('matrix_brightness'))

        self.assertEqual(100.0, device.brightness)

        device.brightness = 50.0

        self.assertEqual('127', self._bw_chroma.get('matrix_brightness'))

        self.assertAlmostEqual(50.0, device.brightness, delta=0.4)

        device.brightness = 0.0

        self.assertEqual('0', self._bw_chroma.get('matrix_brightness'))

        self.assertEqual(0, device.brightness)

    def test_capabilities(self):
        device = self.device

        self.assertEqual(device.capabilities, device._capabilities)

    def test_device_keyboard_game_mode(self):
        device = self.device

        self._bw_chroma.set('game_led_state', '1')
        self.assertTrue(device.game_mode_led)
        device.game_mode_led = False
        self.assertEqual(self._bw_chroma.get('game_led_state'), '0')
        device.game_mode_led = True
        self.assertEqual(self._bw_chroma.get('game_led_state'), '1')

    def test_device_keyboard_macro_mode(self):
        device = self.device

        self._bw_chroma.set('macro_led_state', '1')
        self.assertTrue(device.macro_mode_led)
        device.macro_mode_led = False
        self.assertEqual(self._bw_chroma.get('macro_led_state'), '0')
        device.macro_mode_led = True
        self.assertEqual(self._bw_chroma.get('macro_led_state'), '1')

        self._bw_chroma.set('macro_led_effect', '0')
        self.assertEqual(device.macro_mode_led_effect, openrazer.client.constants.MACRO_LED_STATIC)
        device.macro_mode_led_effect = openrazer.client.constants.MACRO_LED_BLINK
        self.assertEqual(self._bw_chroma.get('macro_led_effect'), str(openrazer.client.constants.MACRO_LED_BLINK))

    def test_device_keyboard_effect_none(self):
        device = self.device

        device.fx.none()

        self.assertEqual(self._bw_chroma.get('matrix_effect_none'), '1')

    def test_device_keyboard_effect_spectrum(self):
        device = self.device

        device.fx.spectrum()

        self.assertEqual(self._bw_chroma.get('matrix_effect_spectrum'), '1')

    def test_device_keyboard_effect_wave(self):
        device = self.device

        device.fx.wave(openrazer.client.constants.WAVE_LEFT)
        self.assertEqual(self._bw_chroma.get('matrix_effect_wave'), str(openrazer.client.constants.WAVE_LEFT))
        device.fx.wave(openrazer.client.constants.WAVE_RIGHT)
        self.assertEqual(self._bw_chroma.get('matrix_effect_wave'), str(openrazer.client.constants.WAVE_RIGHT))

        with self.assertRaises(ValueError):
            device.fx.wave('lalala')

    def test_device_keyboard_effect_wheel(self):
        # Wheel is supported by V4 X, not by the original Chroma fixture.
        device = self.wheel_device

        device.fx.wheel(openrazer.client.constants.WHEEL_LEFT)
        self.assertEqual(self._bw_v4x.get('matrix_effect_wheel'), str(openrazer.client.constants.WHEEL_LEFT))
        device.fx.wheel(openrazer.client.constants.WHEEL_RIGHT)
        self.assertEqual(self._bw_v4x.get('matrix_effect_wheel'), str(openrazer.client.constants.WHEEL_RIGHT))

        with self.assertRaises(ValueError):
            device.fx.wheel('lalala')

    def test_device_keyboard_effect_static(self):
        device = self.device

        device.fx.static(255, 0, 255)
        self.assertEqual(b'\xFF\x00\xFF', self._bw_chroma.get('matrix_effect_static', binary=True))

        for red, green, blue in ((256.0, 0, 0), (0, 256.0, 0), (0, 0, 256.0)):
            with self.assertRaises(ValueError):
                device.fx.static(red, green, blue)

        device.fx.static(256, 0, 700)
        self.assertEqual(b'\xFF\x00\xFF', self._bw_chroma.get('matrix_effect_static', binary=True))

    def test_device_keyboard_effect_reactive(self):
        device = self.device

        time = openrazer.client.constants.REACTIVE_500MS
        device.fx.reactive(255, 0, 255, time)
        self.assertEqual(b'\x01\xFF\x00\xFF', self._bw_chroma.get('matrix_effect_reactive', binary=True))

        for red, green, blue in ((256.0, 0, 0), (0, 256.0, 0), (0, 0, 256.0)):
            with self.assertRaises(ValueError):
                device.fx.reactive(red, green, blue, time)

        device.fx.reactive(256, 0, 700, time)
        self.assertEqual(b'\x01\xFF\x00\xFF', self._bw_chroma.get('matrix_effect_reactive', binary=True))

        with self.assertRaises(ValueError):
            device.fx.reactive(255, 0, 255, 'lalala')

    def test_device_keyboard_effect_breath_single(self):
        device = self.device

        device.fx.breath_single(255, 0, 255)
        self.assertEqual(b'\xFF\x00\xFF', self._bw_chroma.get('matrix_effect_breath', binary=True))

        for red, green, blue in ((256.0, 0, 0), (0, 256.0, 0), (0, 0, 256.0)):
            with self.assertRaises(ValueError):
                device.fx.breath_single(red, green, blue)

        device.fx.breath_single(256, 0, 700)
        self.assertEqual(b'\xFF\x00\xFF', self._bw_chroma.get('matrix_effect_breath', binary=True))

    def test_device_keyboard_effect_breath_dual(self):
        device = self.device

        device.fx.breath_dual(255, 0, 255, 255, 0, 0)
        self.assertEqual(b'\xFF\x00\xFF\xFF\x00\x00', self._bw_chroma.get('matrix_effect_breath', binary=True))

        for r1, g1, b1, r2, g2, b2 in ((256.0, 0, 0, 0, 0, 0), (0, 256.0, 0, 0, 0, 0), (0, 0, 256.0, 0, 0, 0),
                                       (0, 0, 0, 256.0, 0, 0), (0, 0, 0, 0, 256.0, 0), (0, 0, 0, 0, 0, 256.0)):
            with self.assertRaises(ValueError):
                device.fx.breath_dual(r1, g1, b1, r2, g2, b2)

        device.fx.breath_dual(256, 0, 700, 255, 0, 0)
        self.assertEqual(b'\xFF\x00\xFF\xFF\x00\x00', self._bw_chroma.get('matrix_effect_breath', binary=True))

    def test_device_keyboard_effect_breath_random(self):
        device = self.device

        device.fx.breath_random()

        self.assertEqual(self._bw_chroma.get('matrix_effect_breath'), '1')

    def wait_for_frame(self):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            payload = self._bw_chroma.get('matrix_custom_frame', binary=True)
            if len(payload) > 1:
                return payload
            time.sleep(0.01)
        self.fail('Fake ripple worker did not publish a frame')

    def test_device_keyboard_effect_ripple(self):
        device = self.device

        refresh_rate = 0.01
        device.fx.ripple(255, 0, 255, refresh_rate)
        self.addCleanup(device.fx.none)

        custom_effect_payload = self.wait_for_frame()
        self.assertGreater(len(custom_effect_payload), 1)
        self.assertEqual(self._bw_chroma.get('matrix_effect_custom'), '1')

        for red, green, blue in ((256.0, 0, 0), (0, 256.0, 0), (0, 0, 256.0)):
            with self.assertRaises(ValueError):
                device.fx.ripple(red, green, blue, refresh_rate)

        with self.assertRaises(ValueError):
            device.fx.ripple(255, 0, 255, 'lalala')

        device.fx.none()

    def test_device_keyboard_effect_random_ripple(self):
        device = self.device

        refresh_rate = 0.01
        device.fx.ripple_random(refresh_rate)
        self.addCleanup(device.fx.none)

        custom_effect_payload = self.wait_for_frame()
        self.assertGreater(len(custom_effect_payload), 1)
        self.assertEqual(self._bw_chroma.get('matrix_effect_custom'), '1')

        with self.assertRaises(ValueError):
            device.fx.ripple_random('lalala')

        device.fx.none()

    def test_device_keyboard_effect_framebuffer(self):
        device = self.device

        def expected_frame(first_pixel):
            # Six rows of 22 RGB pixels, each preceded by row/start/end bytes.
            return b''.join(bytes((row, 0, 21)) + (first_pixel if row == 0 else bytes(3)) + bytes(63)
                            for row in range(6))

        device.fx.advanced.matrix.set(0, 0, (255, 0, 255))

        self.assertEqual(device.fx.advanced.matrix.get(0, 0), (255, 0, 255))

        device.fx.advanced.draw()
        custom_effect_payload = self._bw_chroma.get('matrix_custom_frame', binary=True)
        self.assertEqual(custom_effect_payload, expected_frame(b'\xFF\x00\xFF'))

        device.fx.advanced.matrix.to_framebuffer()  # Save 255, 0, 255
        device.fx.advanced.matrix.reset()  # Clear FB

        device.fx.advanced.matrix.set(0, 0, (0, 255, 0))

        device.fx.advanced.draw_fb_or()  # Draw FB or'd with Matrix
        custom_effect_payload = self._bw_chroma.get('matrix_custom_frame', binary=True)
        self.assertEqual(custom_effect_payload, expected_frame(b'\xFF\xFF\xFF'))

        # Append that to FB
        device.fx.advanced.matrix.to_framebuffer_or()
        device.fx.advanced.draw()
        custom_effect_payload = self._bw_chroma.get('matrix_custom_frame', binary=True)

        binary = device.fx.advanced.matrix.to_binary()

        self.assertEqual(binary, custom_effect_payload)

    def test_device_keyboard_driver_mode(self):
        # Macro keys now use driver mode, not the removed enable_macros API.
        self.assertEqual(self._startup_device_mode, b'\x03\x00')

    def test_device_keyboard_macro_add(self):
        device = self.device

        url_macro = device.macro.create_url_macro_item('http://example.org')
        device.macro.add_macro('M1', [url_macro])
        self.addCleanup(device.macro.del_macro, 'M1')

        macros = device.macro.get_macros()
        self.assertIn('M1', macros)

        # M6 is valid, and a single macro object is supported by the client.
        device.macro.add_macro('M6', url_macro)
        self.addCleanup(device.macro.del_macro, 'M6')
        self.assertEqual([macro.to_dict() for macro in device.macro.get_macros()['M6']], [url_macro.to_dict()])

        with self.assertRaises(ValueError):
            device.macro.add_macro('M1', 'lalala')  # Not a sequence

        with self.assertRaises(ValueError):
            device.macro.add_macro('M1', ['lalala'])  # Bad element in sequence
        self.assertEqual([macro.to_dict() for macro in device.macro.get_macros()['M1']], [url_macro.to_dict()])

    def test_device_keyboard_macro_del(self):
        device = self.device

        url_macro = device.macro.create_url_macro_item('http://example.org')
        device.macro.add_macro('M2', [url_macro])

        macros = device.macro.get_macros()
        self.assertIn('M2', macros)

        device.macro.del_macro('M2')
        macros = device.macro.get_macros()
        self.assertNotIn('M2', macros)

        device.macro.add_macro('M6', [url_macro])
        device.macro.del_macro('M6')
        self.assertNotIn('M6', device.macro.get_macros())

        with self.assertRaises(ValueError):
            device.macro.del_macro('INVALID_KEY')


if __name__ == "__main__":
    unittest.main()
