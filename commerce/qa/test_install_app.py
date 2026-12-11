"""App installation into a fresh directory: guarded destinations and copied components."""
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import install_app


class InstallTests(unittest.TestCase):
    def test_symlinked_destination_is_rejected_before_any_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            real = root / 'real'
            real.mkdir()
            link = root / 'link'
            link.symlink_to(real, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'destination_is_symlink'):
                install_app.install(link)
            self.assertEqual(list(real.iterdir()), [])

    def test_destination_inside_a_source_component_is_rejected(self):
        inside = install_app.PROJECT / 'commerce' / 'install-test-target'
        with self.assertRaisesRegex(ValueError, 'destination_inside_source_component'):
            install_app.install(inside)
        self.assertFalse(inside.exists())

    def test_destination_inside_pinned_skill_sources_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'sources'
            source.mkdir()
            with patch.dict(os.environ, {'SEALEAP_SOURCE_ROOT': str(source)}):
                with self.assertRaisesRegex(ValueError, 'destination_inside_skill_sources'):
                    install_app.install(source / 'nested')
            self.assertEqual(list(source.iterdir()), [])

    def test_a_missing_skill_source_directory_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'app'
            with patch.dict(os.environ, {'SEALEAP_SOURCE_ROOT': str(Path(folder) / 'absent')}):
                with self.assertRaisesRegex(ValueError, 'skill_source_directory_missing'):
                    install_app.install(target)
            self.assertFalse(target.exists())

    def test_install_components_are_the_documented_set(self):
        self.assertEqual(install_app.COMPONENTS,
                         ('commerce', 'crawlers', 'docs', 'scripts', 'monitor', 'creative', '.agents/skills'))
        # install() copies each component from the project root; a missing one must fail
        # rather than silently shipping an incomplete application.
        source = (Path(__file__).resolve().parents[1] / 'install_app.py').read_text()
        self.assertIn('for component in COMPONENTS', source)
        self.assertIn("PROJECT / component", source)


if __name__ == '__main__':
    unittest.main()
