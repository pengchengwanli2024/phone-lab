"""Persistent smart host-routing policy without taking over existing work."""
from pathlib import Path
import json
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce


class ExecutionRoutingConfiguration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.tmp.name)
        self.counter = 0

    def tearDown(self):
        self.app.autonomy.stop()
        self.tmp.cleanup()

    def key(self):
        self.counter += 1
        return 'routing-' + str(self.counter)

    def configure(self, **updates):
        current = self.app.invoke(
            'commerce_execution_routing_get', {}, 'test'
        )
        body = {
            'enabled': True,
            'priority': ['dsh', 'hermes', 'codex'],
            'expected_revision': current['revision'],
            'idempotency_key': self.key(),
            'confirmed': True,
        }
        body.update(updates)
        return self.app.invoke(
            'commerce_execution_routing_configure', body, 'test'
        )

    def test_default_is_disabled_and_does_not_create_private_configuration(self):
        value = self.app.invoke('commerce_execution_routing_get', {}, 'test')
        self.assertEqual(
            (value['enabled'], value['priority'], value['revision']),
            (False, ['dsh', 'hermes', 'codex'], '0'),
        )
        self.assertFalse(
            (self.app.state / 'conversation-routing.json').exists()
        )
        self.assertEqual(
            {host['id'] for host in value['hosts']},
            {'dsh', 'hermes', 'codex'},
        )

    def test_enable_and_priority_are_versioned_and_saved_private(self):
        saved = self.configure(
            priority=['codex', 'dsh', 'hermes']
        )
        self.assertTrue(saved['enabled'])
        self.assertEqual(saved['priority'], ['codex', 'dsh', 'hermes'])
        self.assertRegex(saved['revision'], r'^[a-f0-9]{64}$')
        path = self.app.state / 'conversation-routing.json'
        self.assertEqual(
            json.loads(path.read_text()),
            {
                'mode': 'auto',
                'enabled': True,
                'priority': ['codex', 'dsh', 'hermes'],
            },
        )
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(
            self.app.invoke('commerce_execution_routing_get', {}, 'test')[
                'revision'
            ],
            saved['revision'],
        )

    def test_revision_conflict_rejects_a_stale_editor(self):
        first = self.configure()
        with self.assertRaisesRegex(ValueError, 'revision_conflict'):
            self.app.invoke(
                'commerce_execution_routing_configure',
                {
                    'enabled': False,
                    'priority': ['hermes', 'dsh', 'codex'],
                    'expected_revision': '0',
                    'idempotency_key': self.key(),
                    'confirmed': True,
                },
                'test',
            )
        self.assertEqual(
            self.app.invoke('commerce_execution_routing_get', {}, 'test')[
                'priority'
            ],
            first['priority'],
        )

    def test_idempotency_reuses_exact_request_and_rejects_changed_body(self):
        current = self.app.invoke(
            'commerce_execution_routing_get', {}, 'test'
        )
        body = {
            'enabled': True,
            'priority': ['hermes', 'dsh', 'codex'],
            'expected_revision': current['revision'],
            'idempotency_key': 'routing-stable',
            'confirmed': True,
        }
        first = self.app.invoke(
            'commerce_execution_routing_configure', body, 'test'
        )
        again = self.app.invoke(
            'commerce_execution_routing_configure', body, 'test'
        )
        self.assertEqual(first['revision'], again['revision'])
        with self.assertRaisesRegex(ValueError, 'idempotency_conflict'):
            self.app.invoke(
                'commerce_execution_routing_configure',
                {**body, 'enabled': False},
                'test',
            )

    def test_invalid_or_explicitly_unconfirmed_changes_are_rejected(self):
        current = self.app.invoke(
            'commerce_execution_routing_get', {}, 'test'
        )
        base = {
            'enabled': True,
            'priority': ['dsh', 'hermes', 'codex'],
            'expected_revision': current['revision'],
            'idempotency_key': self.key(),
            'confirmed': True,
        }
        for changes in (
            {'priority': ['dsh', 'dsh', 'codex']},
            {'priority': ['dsh', 'hermes']},
            {'confirmed': False},
            {'expected_revision': 'bad'},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.app.invoke(
                    'commerce_execution_routing_configure',
                    {**base, **changes},
                    'test',
                )

    def test_get_and_configure_are_registered_tools(self):
        from service import TOOLS
        names = {item[0] for item in TOOLS}
        self.assertIn('commerce_execution_routing_get', names)
        self.assertIn('commerce_execution_routing_configure', names)


if __name__ == '__main__':
    unittest.main()
