"""Goal plans project to original tasks, attempts and artifacts without execution."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture_product_workspace import seed
from goal_trace import canonical, digest
from service import Commerce


class GoalTraceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)
        self.case_id = seed(self.app)
        workspace = self.app.product_workspace.get(self.case_id)
        self.task = self.app.invoke(
            'commerce_task_create',
            {
                'idempotency_key': 'goal-trace-task',
                'kind': 'analysis',
                'input': {
                    'title': '合成目标步骤任务',
                    'organization_case': self.case_id,
                    'demo': True,
                    'private_note': '不应进入目标追踪',
                },
            },
            'test',
        )
        payload = {
            'goal': '合成目标：完成研究、执行与产物核对',
            'steps': [
                {
                    'id': 'step_research',
                    'title': '核对研究来源',
                    'task_id': self.task['id'],
                },
                {
                    'id': 'step_delivery',
                    'title': '准备本地交付',
                },
            ],
            'graph': {
                'edges': [
                    {'from': 'step_research', 'to': 'step_delivery'},
                ],
                'positions': {
                    'step_research': {'x': 40, 'y': 40},
                    'step_delivery': {'x': 280, 'y': 40},
                },
            },
        }
        self.plan = self.app.invoke(
            'commerce_workflow_plan_save',
            {
                'case_id': self.case_id,
                'payload': payload,
                'expected_revision': workspace['forms']['plan']['revision'],
                'expected_source_sha256': workspace['source_sha256'],
            },
            'test',
        )
        with self.app.core.db() as db:
            db.execute(
                'INSERT INTO task_runs VALUES (?,?,?,?,?,?,?,?,?,?)',
                (
                    self.task['id'],
                    'report',
                    100.0,
                    101.0,
                    102.0,
                    'test',
                    0.0,
                    '{"status":"completed"}',
                    None,
                    1,
                ),
            )
            db.execute(
                'INSERT INTO agent_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (
                    'run-trace',
                    'agent:trace',
                    '{}',
                    json.dumps({'question': '合成问题'}),
                    'completed',
                    99.0,
                    103.0,
                    'test',
                    0.0,
                    '{}',
                    '[]',
                ),
            )
            db.execute(
                'INSERT INTO agent_actions VALUES (?,?,?,?)',
                ('run-trace', 'proposal-trace', self.task['id'], 99.0),
            )
            db.execute(
                'INSERT INTO agent_host_attempts '
                '(id,task_id,run_id,phase,generation,parent_owner,host_id,request,status,'
                'worker,token_sha,expires,result,receipt,finish_sha,created,updated) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (
                    'attempt-trace',
                    self.task['id'],
                    'run-trace',
                    'execute',
                    1,
                    'parent',
                    'codex',
                    '{}',
                    'completed',
                    'worker',
                    None,
                    0.0,
                    '{}',
                    '{}',
                    digest({}),
                    99.0,
                    103.0,
                ),
            )
            artifact = {
                'task_id': self.task['id'],
                'kind': 'synthetic',
                'result': '可追踪产物',
            }
            db.execute(
                'INSERT INTO org_artifacts VALUES (?,?,?,?,?,?,?)',
                (
                    'a' * 32,
                    self.case_id,
                    'goal_trace_fixture',
                    'goal-trace-artifact',
                    canonical(artifact),
                    digest(artifact),
                    '2026-11-29T00:00:00+00:00',
                ),
            )

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def test_plan_steps_project_to_exact_task_attempt_and_artifact(self):
        result = self.app.invoke(
            'commerce_goal_trace_get',
            {'case_id': self.case_id},
            'test',
        )
        self.assertEqual(result['goal'], '合成目标：完成研究、执行与产物核对')
        self.assertTrue(result['demo'])
        self.assertTrue(result['read_only'])
        self.assertFalse(result['actions_enabled'])
        self.assertEqual(result['summary']['steps'], 2)
        self.assertEqual(result['summary']['linked_steps'], 1)
        self.assertEqual(result['summary']['unlinked_steps'], 1)
        linked, unlinked = result['steps']
        self.assertEqual(linked['task']['id'], self.task['id'])
        self.assertEqual(linked['local_attempts'][0]['status'], 'completed')
        self.assertEqual(linked['runs'][0]['id'], 'run-trace')
        self.assertEqual(linked['host_attempts'][0]['host'], 'codex')
        self.assertIn('a' * 32, [item['id'] for item in linked['artifacts']])
        self.assertIn('task_unlinked', unlinked['unresolved'])
        rendered = json.dumps(result, ensure_ascii=False)
        self.assertNotIn('private_note', rendered)
        self.assertNotIn('不应进入目标追踪', rendered)
        self.assertNotIn('合成问题', rendered)
        self.assertRegex(result['trace_sha256'], r'^[a-f0-9]{64}$')

    def test_trace_is_registered_read_only_and_rejects_unknown_case(self):
        import mcp_server
        from service import TOOLS

        self.assertIn('commerce_goal_trace_get', {item[0] for item in TOOLS})
        self.assertIn('commerce_goal_trace_get', mcp_server.CONTROL_READ_ONLY)
        with self.assertRaisesRegex(ValueError, 'organization_case_not_found'):
            self.app.invoke(
                'commerce_goal_trace_get',
                {'case_id': 'missing-case'},
                'test',
            )


if __name__ == '__main__':
    unittest.main()
