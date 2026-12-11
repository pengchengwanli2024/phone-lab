"""Production public-source privacy scan and synthetic detection coverage."""
from pathlib import Path
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))
from source_privacy import scan_public_sources


class SourcePrivacyTests(unittest.TestCase):
    def test_current_public_text_passes_shared_privacy_scan(self):
        result = scan_public_sources(ROOT)
        self.assertEqual(result['schema'], 'commerce-public-source-privacy-v1')
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['findings'], [])
        self.assertGreater(result['files_checked'], 100)
        self.assertFalse(result['independently_reviewed'])

    def test_scan_detects_categories_without_returning_values(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / 'ios/example.md'
            target.parent.mkdir(parents=True)
            target.write_text(
                'home /' + 'Users/synthetic-private/project\n'
                'mail synthetic' + '@example.invalid\n'
                'bundle com.' + 'synthetic.example\n'
                'device 00000000-' + '1111222233334444\n'
                'profile 11111111-' + '2222-3333-4444-555555555555\n'
                'DEVELOPMENT_TEAM=' + 'ABCDEFGHIJ\n'
                'Apple Development: synthetic' + '@example.invalid\n'
            )
            result = scan_public_sources(root)
            self.assertEqual(result['status'], 'review_required')
            self.assertEqual(
                set(result['findings'][0]['categories']),
                {
                    'local_home_path',
                    'email',
                    'device_udid',
                    'profile_uuid',
                    'team_literal',
                    'apple_identity',
                },
            )
            rendered = json.dumps(result)
            self.assertNotIn('synthetic-private', rendered)
            self.assertNotIn('ABCDEFGHIJ', rendered)

    def test_scan_covers_android_and_network_directories(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for rel in ('android/note.md', 'network/note.md'):
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('home /' + 'Users/synthetic-private/project\n')
            result = scan_public_sources(root)
            self.assertEqual(result['status'], 'review_required')
            paths = {item['path'] for item in result['findings']}
            self.assertEqual(paths, {'android/note.md', 'network/note.md'})


if __name__ == '__main__':
    unittest.main()
