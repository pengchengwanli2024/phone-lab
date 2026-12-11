"""Cross-channel read observations deduplicate without claiming platform-wide coverage."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import Commerce, TOOLS


class ChannelEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Commerce(self.temp.name)

    def tearDown(self):
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def observation(self, **changes):
        value = {
            'operation': 'read',
            'channel': 'desktop_browser',
            'platform': 'ozon',
            'account_ref': 'synthetic-account-a',
            'object_type': 'comment',
            'object_id': 'product-100',
            'source_record_id': 'review-7',
            'observed_at': '2026-11-30T10:00:00+00:00',
            'content_sha256': 'a' * 64,
            'outcome': 'ready',
            'error_code': None,
            'page': {
                'index': 0,
                'size': 20,
                'seen': 1,
                'next_cursor': None,
                'state': 'complete',
            },
            'rate_limit': {'state': 'ok', 'remaining': 50, 'reset_at': None},
            'device': None,
        }
        value.update(changes)
        return value

    def record(self, key='record', **changes):
        return self.app.invoke(
            'commerce_channel_evidence_record',
            {'observation': self.observation(**changes), 'idempotency_key': key},
            'test',
        )

    def test_same_source_seen_on_phone_and_desktop_keeps_one_evidence_and_two_sightings(self):
        desktop = self.record('desktop')
        phone = self.record(
            'phone',
            channel='phone_browser',
            account_ref='synthetic-account-b',
            observed_at='2026-11-30T10:01:00+00:00',
            device={
                'device_id': 'synthetic-device',
                'lease_id': 'synthetic-lease',
                'control_indicator': 'status_icon',
                'business_capture_excludes_indicator': True,
            },
        )
        self.assertEqual(desktop['id'], phone['id'])
        self.assertFalse(desktop['duplicate'])
        self.assertTrue(phone['duplicate'])
        self.assertEqual(phone['channel_count'], 2)
        self.assertEqual(phone['account_count'], 2)
        self.assertEqual({row['channel'] for row in phone['sightings']}, {'desktop_browser', 'phone_browser'})
        self.assertFalse(phone['coverage']['platform_total_claimed'])

    def test_changed_content_creates_new_revision_and_keeps_old_evidence(self):
        first = self.record('first')
        second = self.record('second', content_sha256='b' * 64)
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(second['revision'], 2)
        self.assertEqual(second['supersedes'], first['id'])
        listed = self.app.invoke(
            'commerce_channel_evidence_list',
            {'platform': 'ozon', 'object_type': 'comment', 'object_id': 'product-100'},
            'test',
        )
        self.assertEqual(len(listed['items']), 2)

    def test_phone_observation_requires_a_lease_and_indicator_outside_business_capture(self):
        with self.assertRaisesRegex(ValueError, 'channel_phone_device_lease_required'):
            self.record(channel='phone_app')
        with self.assertRaisesRegex(ValueError, 'channel_control_indicator_inside_capture'):
            self.record(
                channel='phone_app',
                device={
                    'device_id': 'synthetic-device',
                    'lease_id': 'synthetic-lease',
                    'control_indicator': 'status_icon',
                    'business_capture_excludes_indicator': False,
                },
            )

    def test_publish_or_reply_cannot_use_the_read_observation_contract(self):
        with self.assertRaisesRegex(ValueError, 'channel_action_requires_owning_contract'):
            self.record(operation='reply')
        self.assertEqual(self.app.invoke('commerce_channel_evidence_list', {}, 'test')['items'], [])

    def test_rate_limit_cancel_failure_and_unknown_are_distinct_and_not_completion(self):
        values = {}
        for outcome in ('rate_limited', 'cancelled', 'failed', 'unknown'):
            changes = {
                'outcome': outcome,
                'content_sha256': None,
                'error_code': outcome,
                'rate_limit': {
                    'state': 'limited' if outcome == 'rate_limited' else 'unknown',
                    'remaining': 0 if outcome == 'rate_limited' else None,
                    'reset_at': None,
                },
                'page': {
                    'index': 0,
                    'size': 20,
                    'seen': 0,
                    'next_cursor': None,
                    'state': 'unknown',
                },
            }
            values[outcome] = self.record(outcome, source_record_id='review-' + outcome, **changes)
        self.assertEqual(set(values), {'rate_limited', 'cancelled', 'failed', 'unknown'})
        self.assertTrue(all(row['coverage']['outcome'] != 'ready' for row in values.values()))

    def test_page_more_requires_cursor_and_complete_rejects_cursor(self):
        with self.assertRaisesRegex(ValueError, 'channel_invalid_page'):
            self.record(page={'index': 0, 'size': 20, 'seen': 20, 'next_cursor': None, 'state': 'more'})
        with self.assertRaisesRegex(ValueError, 'channel_invalid_page'):
            self.record(page={'index': 0, 'size': 20, 'seen': 20, 'next_cursor': 'next', 'state': 'complete'})

    def test_idempotency_exact_replay_and_conflict(self):
        first = self.record('same')
        replay = self.record('same')
        self.assertEqual(first['id'], replay['id'])
        self.assertTrue(replay['replayed'])
        with self.assertRaisesRegex(ValueError, 'channel_idempotency_conflict'):
            self.record('same', content_sha256='c' * 64)

    def test_tools_are_registered_and_list_filters_do_not_write(self):
        names = {row[0] for row in TOOLS}
        self.assertTrue({
            'commerce_channel_evidence_record',
            'commerce_channel_evidence_list',
            'commerce_channel_evidence_get',
        }.issubset(names))
        created = self.record()
        fetched = self.app.invoke('commerce_channel_evidence_get', {'evidence_id': created['id']}, 'test')
        self.assertEqual(fetched['id'], created['id'])
        self.assertEqual(
            self.app.invoke('commerce_channel_evidence_list', {'channel': 'desktop_tool'}, 'test')['items'],
            [],
        )


if __name__ == '__main__':
    unittest.main()
