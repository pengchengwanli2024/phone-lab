"""PWA shell, manifest and offline cache boundaries."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mobile_app


class MobileAppTests(unittest.TestCase):
    def test_page_inlines_shell_and_has_no_runtime_external_assets(self):
        page = mobile_app.page()
        self.assertIn('Phone-Lab', page)
        self.assertIn('远程入口保持关闭', page)
        self.assertIn('/mobile/sw.js', page)
        self.assertIn('/mobile/manifest.webmanifest', page)
        self.assertNotIn('/* INLINE_CSS */', page)
        self.assertNotIn('/* INLINE_JS */', page)
        self.assertNotIn('https://', page)

    def test_manifest_is_standalone_local_scope(self):
        value = json.loads(mobile_app.manifest())
        self.assertEqual(value['start_url'], '/mobile/')
        self.assertEqual(value['scope'], '/mobile/')
        self.assertEqual(value['display'], 'standalone')
        self.assertEqual(value['lang'], 'zh-CN')
        self.assertTrue(value['icons'])

    def test_service_worker_caches_shell_but_never_api_responses(self):
        source = mobile_app.service_worker()
        self.assertIn("const SHELL = '/mobile/'", source)
        self.assertIn("const OFFLINE = '/mobile/offline.html'", source)
        self.assertIn('caches.open(CACHE)', source)
        self.assertIn("url.pathname === SHELL", source)
        self.assertNotIn("cache.put('/v1", source)
        self.assertNotIn("'/v1/mobile/data'", source)
        self.assertNotIn("'/v1/mobile/session'", source)

    def test_icon_is_local_svg(self):
        icon = mobile_app.icon()
        self.assertTrue(icon.lstrip().startswith('<svg'))
        self.assertNotIn('<script', icon)
        self.assertNotIn('href="http', icon)
        self.assertNotIn('src="http', icon)


if __name__ == '__main__':
    unittest.main()
