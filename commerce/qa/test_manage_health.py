"""Exit codes of the health command; no service, network or writes."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import manage


class HealthExitTests(unittest.TestCase):
    def test_only_a_healthy_platform_exits_zero(self):
        self.assertEqual(manage.health_exit('ok'), 0)
        self.assertEqual(manage.health_exit('warning'), 1)
        self.assertEqual(manage.health_exit('unknown'), 1)
        self.assertEqual(manage.health_exit('critical'), 2)

    def test_an_unexpected_status_never_looks_healthy(self):
        for value in ('something_new', '', None, 'OK'):
            with self.subTest(value=value): self.assertEqual(manage.health_exit(value), 1)

    def test_health_and_restore_drill_are_known_commands(self):
        import argparse
        source = (Path(__file__).resolve().parents[1] / 'manage.py').read_text()
        self.assertIn("'health'", source)
        self.assertIn("'restore-drill'", source)


if __name__ == '__main__':
    unittest.main()
