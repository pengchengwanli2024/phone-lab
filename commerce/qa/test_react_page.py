"""The shared page artifact: embedded documents, cache keys and document stripping."""
import base64
import gzip
from hashlib import sha256
import re
import sys
from pathlib import Path
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import react_page


class ReactPageTests(unittest.TestCase):
    def test_every_embedded_document_is_present_and_base64(self):
        found = react_page.payloads()
        self.assertEqual(set(found), set(react_page.DOCUMENTS + react_page.MODULES))
        for name, value in found.items():
            with self.subTest(document=name):
                self.assertGreater(len(value), 1024)
                self.assertRegex(value, r'^[A-Za-z0-9+/]+={0,2}$')

    def test_browser_artifact_strips_payloads_but_keeps_fetchable_markers(self):
        html = react_page.without_documents((react_page.ROOT / 'web/workbench.html').read_text())
        for name in react_page.DOCUMENTS + react_page.MODULES:
            marker = ('<script id="commerce-embedded-%s" type="application/octet-stream" '
                      'data-commerce-fetch="1"></script>') % name
            self.assertIn(marker, html)
        self.assertIsNone(re.search(r'<script id="commerce-embedded-[a-z-]+" '
                                    r'type="application/octet-stream">[A-Za-z0-9+/]{1024,}', html))

    def test_system_module_matches_shell_digest_and_keeps_legacy_document_registry(self):
        web = react_page.ROOT / 'web'
        template = (web / 'workbench.html').read_text()
        old_document_pattern = r'<script id="commerce-embedded-([a-z-]+)" type="application/octet-stream">'
        self.assertEqual(set(re.findall(old_document_pattern, template)), set(react_page.DOCUMENTS))
        script = gzip.decompress(base64.b64decode(react_page.payloads()['system-pages']))
        self.assertIn(b'CommerceSystemPages', script)
        self.assertIn(sha256(script).hexdigest(), (web / 'workbench.bundle.js').read_text())

    def test_template_version_is_a_five_part_cache_key(self):
        version = react_page.template_version()
        self.assertEqual(len(version), 5)
        self.assertTrue(Path(version[0]).is_file())
        self.assertIsInstance(version[4], int)

    def test_inline_page_carries_style_kit_and_script_without_placeholders(self):
        html = react_page.page(documents=True)
        for placeholder in ('/* INLINE_STYLE */', '/* INLINE_KIT */', '/* INLINE_APP */'):
            self.assertNotIn(placeholder, html)
        self.assertGreater(len(html), 500000)
        self.assertIn('commerce-embedded-legacy', html)


if __name__ == '__main__':
    unittest.main()
