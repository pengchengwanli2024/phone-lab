"""Reading and tapping by text go through the same control lease and adb path."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import phone_bridge
from phone_bridge import PhoneBridge

DUMP = (Path(__file__).with_name('fixtures') / 'phone_screen_synthetic.xml').read_bytes()


class Result:
    def __init__(self, stdout=b'', returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, b'', returncode


class ScreenActions(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        config = Path(self.folder.name) / 'config.json'
        config.write_text('{"android_serial": "synthetic-device"}')
        self.calls = []
        self.dump = DUMP

        def run(argv, **kwargs):
            self.calls.append(argv)
            if 'uiautomator' in ' '.join(argv):
                return Result(self.dump)
            return Result()
        patches = [patch.object(phone_bridge, 'CONFIG', config), patch('phone_bridge.subprocess.run', side_effect=run)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.bridge = PhoneBridge()
        self.addCleanup(self.bridge.stop)
        self.bridge._probe_size = lambda: (1080, 2400)
        self.bridge._adb = lambda: '/synthetic/adb'

    def taps(self):
        return [c for c in self.calls if 'swipe' in c]

    def test_reading_and_text_taps_need_control_before_any_device_command(self):
        for payload in ({'action': 'read_screen'}, {'action': 'tap_text', 'text': '搜索'}):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, '^phone_control_required$'):
                self.bridge.input(payload)
        self.assertEqual(self.calls, [])

    def test_read_screen_returns_app_text_without_system_ui(self):
        self.bridge._control = object()
        result = self.bridge.input({'action': 'read_screen'})
        labels = [n['text'] or n['description'] for n in result['nodes']]
        self.assertIn('搜索', labels)
        self.assertNotIn('受控中 · Phone-Lab', labels)
        self.assertEqual(result['system_ui_excluded'], 3)
        self.assertEqual(self.taps(), [], 'reading never taps')
        command = ' '.join(self.calls[-1])
        self.assertIn('-s synthetic-device', command)
        self.assertIn('rm -f /data/local/tmp/phonelab-window.xml', command)
        self.assertTrue(command.rstrip().endswith('exit $status'))

    def test_tap_text_taps_the_single_match_centre(self):
        self.bridge._control = object()
        result = self.bridge.input({'action': 'tap_text', 'text': '搜索'})
        self.assertTrue(result['performed'])
        self.assertEqual(result['target']['center'], [140, 160])
        self.assertEqual(self.taps()[-1][-5:], ['140', '160', '140', '160', '60'])

    def test_ambiguous_or_missing_text_reports_choices_and_never_taps(self):
        self.bridge._control = object()
        ambiguous = self.bridge.input({'action': 'tap_text', 'text': '加入购物车'})
        self.assertEqual((ambiguous['ok'], ambiguous['performed'], ambiguous['error']), (False, False, 'phone_text_ambiguous'))
        self.assertEqual(len(ambiguous['candidates']), 2)
        missing = self.bridge.input({'action': 'tap_text', 'text': '不存在的按钮'})
        self.assertEqual((missing['error'], missing['candidates']), ('phone_text_not_found', []))
        disabled = self.bridge.input({'action': 'tap_text', 'text': '已售罄'})
        self.assertEqual(disabled['error'], 'phone_text_not_found')
        indicator = self.bridge.input({'action': 'tap_text', 'text': '受控中'})
        self.assertEqual(indicator['error'], 'phone_text_not_found', 'the control indicator is never a tap target')
        self.assertEqual(self.taps(), [])
        chosen = self.bridge.input({'action': 'tap_text', 'text': '加入购物车', 'index': 1})
        self.assertEqual(chosen['target']['center'], [290, 950])

    def test_unreadable_dump_is_an_error_not_an_empty_screen(self):
        self.bridge._control = object()
        self.dump = b'ERROR: could not get idle state.'
        with self.assertRaisesRegex(ValueError, '^phone_screen_unreadable$'):
            self.bridge.input({'action': 'read_screen'})
        with self.assertRaisesRegex(ValueError, '^phone_screen_unreadable$'):
            self.bridge.input({'action': 'tap_text', 'text': '搜索'})
        self.assertEqual(self.taps(), [])

    def test_capabilities_advertise_screen_reading(self):
        device = self.bridge.status()['devices'][0]
        self.assertTrue(device['capabilities']['read_screen'])
        self.assertTrue(device['capabilities']['tap_text'])


if __name__ == '__main__':
    unittest.main()
