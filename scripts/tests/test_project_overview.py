"""The five overview documents remain structurally complete and navigable."""
from pathlib import Path
import shutil
import tempfile
import unittest

from scripts.check_project_overview import check

ROOT = Path(__file__).resolve().parents[2]


class ProjectOverviewTests(unittest.TestCase):
    def test_current_overview_has_all_requirements_tasks_and_links(self):
        result = check(ROOT)
        self.assertEqual(result['status'], 'passed', result['errors'])
        self.assertEqual(result['files'], 6)
        self.assertEqual(result['requirements'], 42)
        self.assertEqual(result['tasks'], 14)
        self.assertEqual(result['diagrams'], 3)
        self.assertGreater(result['links'], 100)

    def test_missing_requirement_and_broken_link_fail_the_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(ROOT / 'docs/project-overview', root / 'docs/project-overview')
            product = root / 'docs/project-overview/产品需求规格说明书.md'
            text = product.read_text()
            start = text.index('**O06')
            end = text.find('\n## ', start)
            if end < 0:
                end = len(text)
            product.write_text(text[:start] + text[end:])
            development = root / 'docs/project-overview/业务开发与验收指南.md'
            development.write_text(
                development.read_text().replace(
                    '../../commerce/qa/test_cost_scenarios.py',
                    '../../commerce/qa/missing-test.py',
                )
            )
            result = check(root)
            self.assertEqual(result['status'], 'failed')
            codes = {item['code'] for item in result['errors']}
            self.assertIn('overview_requirement_set_mismatch', codes)
            self.assertIn('overview_broken_links', codes)


if __name__ == '__main__':
    unittest.main()
