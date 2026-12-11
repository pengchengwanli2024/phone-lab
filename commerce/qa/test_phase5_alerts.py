"""Offline unit tests for commerce/phase5_alerts.py (expiry & credential alerts -> ops_alerts + Feishu).

Zero network calls; synthetic secrets/tokens and deterministic clock only.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hmac
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))

from commerce_core import Core
from compliance_vault import ComplianceVault
from feishu_longconn import FeishuLongConn
from ops_alerts import OperationsAlerts
from phase5_alerts import (
    MCP_ANNOTATIONS,
    OPS_SCOPE,
    READ_ONLY,
    SCHEMA_PREVIEW,
    SCHEMA_SYNC,
    TOOL_SPECS,
    Phase5Alerts,
    definitions,
)
from platform_oauth import PlatformOAuthVault

# Distinct synthetic secret canaries used to verify zero secret leakage across SQLite, alerts, and Feishu cards.
AMZ_CLIENT_ID = 'amzn1.application-oa2-client.synthetic-p5-01'
AMZ_CLIENT_SECRET = 'synthetic-amz-secret-canary-p5-alerts-01'
AMZ_REFRESH = 'Atzr|synthetic-amz-refresh-canary-p5-alerts-01'
AMZ_ACCESS = 'Atza|synthetic-amz-access-canary-p5-alerts-01'

ML_CLIENT_ID = '881122334455'
ML_CLIENT_SECRET = 'synthetic-ml-secret-canary-p5-alerts-02'
ML_REFRESH = 'TG-synthetic-ml-refresh-canary-p5-alerts-02'
ML_ACCESS = 'APP_USR-synthetic-ml-access-canary-p5-alerts-02'

TT_APP_KEY = 'synthetic-tt-key-p5-03'
TT_APP_SECRET = 'synthetic-tt-secret-canary-p5-alerts-03'
TT_REFRESH_1 = 'ROW_synthetic-tt-refresh-v1-canary-p5-03'
TT_REFRESH_2 = 'ROW_synthetic-tt-refresh-v2-canary-p5-03'
TT_ACCESS_2 = 'ROW_synthetic-tt-access-v2-canary-p5-03'

FS_APP_ID = 'cli_synthetic_p5_alerts_01'
FS_APP_SECRET = 'synthetic-feishu-app-secret-canary-p5-01'
FS_ENCRYPT_KEY = 'synthetic-feishu-encrypt-key-canary-p5-01'
FS_VERIFY_TOKEN = 'synthetic-feishu-verify-token-canary-p5-01'
OWNER_1 = 'ou_synthetic_owner_p5_01'
OWNER_2 = 'ou_synthetic_owner_p5_02'
EVIDENCE_SHA = 'a' * 64


class FakeClock:
    # 2026-06-05T12:00:00Z
    def __init__(self, start=1_780_660_800.0):
        self.now = float(start)
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            return self.now

    def advance(self, seconds):
        with self._lock:
            self.now += float(seconds)
            return self.now


class Phase5AlertsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / 'commerce.sqlite'
        self.core = Core(self.db_path)
        self.clock = FakeClock()
        self.ops = OperationsAlerts(self.core)
        self.compliance = ComplianceVault(self.core)
        self.oauth = PlatformOAuthVault(self.core, self.root, clock=self.clock)
        self.feishu = FeishuLongConn(
            self.core,
            self.root,
            handlers={'ack_alert': self._ack_alert_handler},
            sdk_loader=lambda: None,
            environ={},
        )
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.feishu.stop()
        except Exception:
            pass
        try:
            self.core.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _ack_alert_handler(self, context):
        target = context['target']
        alert_id = target['alert_id']
        source_sha = target['source_sha256']
        for alert in self.ops.list(demo=False)['alerts']:
            if alert['id'] == alert_id:
                if not hmac.compare_digest(str(alert.get('source_sha256') or ''), source_sha):
                    raise ValueError('alert_source_changed')
                ack = self.ops.acknowledge(alert_id, demo=False)
                return {
                    'acknowledged': True,
                    'source': 'ops_alerts',
                    'alert_id': alert_id,
                    'status': ack['status'],
                    'actor_open_id': context['actor_open_id'],
                    'external_execution_allowed': False,
                }
        raise ValueError('alert_not_found')

    def _configure_feishu(self, open_ids=None):
        self.feishu.configure({
            'app_id': FS_APP_ID,
            'app_secret': FS_APP_SECRET,
            'encrypt_key': FS_ENCRYPT_KEY,
            'verification_token': FS_VERIFY_TOKEN,
            'allowed_open_ids': list(open_ids if open_ids is not None else [OWNER_1, OWNER_2]),
            'enabled': False,
            'app_label': 'Phase5 Ops Bot',
        })

    def _seed_expiring_cert(self, sku='SKU-ALPHA-01', market_id='amazon_us', cert_type='FCC', expires_at='2026-06-20', key='idem-cert-1'):
        return self.compliance.upsert(
            sku=sku,
            market_id=market_id,
            cert_type=cert_type,
            certificate_ref='FCC-SYNTH-2026-001',
            evidence_sha256=EVIDENCE_SHA,
            issuer='Synthetic Test Lab',
            issued_at='2025-06-01',
            expires_at=expires_at,
            confirmed=True,
            idempotency_key=key,
            as_of_date='2026-06-05',
        )

    def _seed_oauth_alerts(self):
        # 1. expiring_soon (within 300s Amazon refresh-ahead window)
        self.oauth.configure_connection(
            'amz-us-main',
            platform='amazon',
            market='US',
            label='Amazon US Main',
            client_id=AMZ_CLIENT_ID,
            client_secret=AMZ_CLIENT_SECRET,
            refresh_token=AMZ_REFRESH,
            access_token=AMZ_ACCESS,
            access_expires_at=self.clock() + 180,
        )
        # 2. revoked
        self.oauth.configure_connection(
            'tt-us-main',
            platform='tiktok',
            market='US',
            label='TikTok US Main',
            client_id=TT_APP_KEY,
            client_secret=TT_APP_SECRET,
            refresh_token=TT_REFRESH_1,
        )
        self.oauth.revoke_connection('tt-us-main', reason='upstream_invalid_grant')
        # 3. expired (no access token yet)
        self.oauth.configure_connection(
            'ml-mx-main',
            platform='mercado',
            market='MX',
            label='Mercado MX Main',
            client_id=ML_CLIENT_ID,
            client_secret=ML_CLIENT_SECRET,
            refresh_token=ML_REFRESH,
        )

    def _make_alerts(self, feishu_sender=None):
        return Phase5Alerts(
            self.core,
            self.compliance,
            self.oauth,
            self.feishu,
            ops_alerts=self.ops,
            clock=self.clock,
            feishu_sender=feishu_sender,
        )

    def test_preview_is_strictly_readonly_zero_db_writes_and_no_vault_file_created(self):
        alerts = self._make_alerts()
        files_before = sorted(p.name for p in self.root.iterdir())
        with self.core.db() as db:
            ver_before = db.execute('PRAGMA data_version').fetchone()[0]
            counts_before = {
                tbl: db.execute(f'SELECT COUNT(*) FROM {tbl}').fetchone()[0]
                for tbl in ('ops_events', 'ops_alerts', 'ops_audit', 'feishu_longconn_cards', 'phase5_alert_state', 'phase5_alert_deliveries')
            }

        empty_preview = alerts.preview()
        self.assertEqual(empty_preview['schema'], SCHEMA_PREVIEW)
        self.assertTrue(empty_preview['read_only'])
        self.assertTrue(empty_preview['dry_run'])
        self.assertFalse(empty_preview['external_execution_allowed'])
        self.assertEqual(empty_preview['summary']['active_candidates'], 0)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), files_before)
        self.assertFalse((self.root / 'platform-oauth-vault.json').exists())

        with self.core.db() as db:
            ver_after_empty = db.execute('PRAGMA data_version').fetchone()[0]
            counts_after_empty = {
                tbl: db.execute(f'SELECT COUNT(*) FROM {tbl}').fetchone()[0]
                for tbl in counts_before
            }
        self.assertEqual(ver_after_empty, ver_before)
        self.assertEqual(counts_after_empty, counts_before)

        # Seed real expiring cert + OAuth alerts, then confirm preview STILL does zero writes.
        self._seed_expiring_cert(expires_at='2026-06-20')
        self._seed_oauth_alerts()
        with self.core.db() as db:
            counts_pre = {
                tbl: db.execute(f'SELECT COUNT(*) FROM {tbl}').fetchone()[0]
                for tbl in counts_before
            }

        populated = alerts.preview(within_days=30, include_cards=True)
        self.assertEqual(populated['summary']['active_candidates'], 4)
        self.assertEqual(populated['summary']['would_create'], 4)
        self.assertEqual(populated['summary']['p0_count'], 2)  # tt revoked + ml expired
        self.assertEqual(populated['summary']['p1_count'], 2)  # cert expiring + amz expiring_soon
        for item in populated['items']:
            self.assertIn('feishu_card_preview', item)
            self.assertEqual(item['feishu_card_preview']['action'], 'ack_alert')
            self.assertEqual(item['feishu_card_preview']['expected_sha256'], item['source_sha256'])

        with self.core.db() as db:
            counts_post = {
                tbl: db.execute(f'SELECT COUNT(*) FROM {tbl}').fetchone()[0]
                for tbl in counts_before
            }
        self.assertEqual(counts_post, counts_pre)

    def test_dedupe_across_repeated_scans_day_tick_and_preserved_acknowledgement(self):
        self._seed_expiring_cert(sku='SKU-DEDUPE-1', expires_at='2026-06-20', key='idem-d1')
        self._seed_expiring_cert(sku='SKU-EXPIRED-1', market_id='amazon_eu', cert_type='CE_UKCA', expires_at='2026-06-01', key='idem-d2')
        self._seed_oauth_alerts()

        alerts = self._make_alerts()
        r1 = alerts.sync(within_days=30)
        self.assertEqual(r1['schema'], SCHEMA_SYNC)
        self.assertTrue(r1['dry_run_feishu'])
        self.assertFalse(r1['external_execution_performed'])
        self.assertEqual(r1['summary']['created'], 5)
        self.assertEqual(r1['summary']['unchanged'], 0)
        self.assertEqual(r1['summary']['auto_resolved'], 0)

        # Must appear natively inside OperationsAlerts.list(demo=False) & export(demo=False)!
        listed = self.ops.list(demo=False)
        self.assertEqual(len(listed['alerts']), 5)
        exported = self.ops.export(demo=False)
        self.assertIn('compliance_cert_expiring', exported['content'])
        self.assertIn('oauth_token_revoked', exported['content'])

        with self.core.db() as db:
            audit_count_after_r1 = db.execute('SELECT COUNT(*) FROM ops_audit WHERE scope=?', (OPS_SCOPE,)).fetchone()[0]
        self.assertEqual(audit_count_after_r1, 5)

        # Repeated scan on same state -> ZERO duplicate alerts and ZERO extra ops_audit rows.
        r2 = alerts.sync(within_days=30)
        self.assertEqual(r2['summary']['created'], 0)
        self.assertEqual(r2['summary']['updated'], 0)
        self.assertEqual(r2['summary']['unchanged'], 5)
        with self.core.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ops_alerts WHERE scope=?', (OPS_SCOPE,)).fetchone()[0], 5)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ops_audit WHERE scope=?', (OPS_SCOPE,)).fetchone()[0], 5)

        # Acknowledge the expiring cert alert, then advance clock 1 day (days_remaining 15 -> 14, same expires_at).
        expiring_alert = next(a for a in listed['alerts'] if a['kind'] == 'compliance_cert_expiring')
        orig_sha = expiring_alert['source_sha256']
        orig_alert_sha = expiring_alert['alert_sha256']
        ack_res = self.ops.acknowledge(expiring_alert['id'], demo=False)
        self.assertEqual(ack_res['status'], 'acknowledged')

        self.clock.advance(86400)
        # Preview reports updated live days_remaining=14 while predicting planned_action='unchanged' (stable alert_version!).
        prev_day2 = alerts.preview(within_days=30, include_cards=False)
        prev_cert = next(i for i in prev_day2['items'] if i['alert_id'] == expiring_alert['id'])
        self.assertEqual(prev_cert['days_remaining'], 14)
        self.assertEqual(prev_cert['planned_action'], 'unchanged')

        r3 = alerts.sync(within_days=30)
        # Advancing 1 day transitions amz-us-main from expiring_soon -> expired (1 auto_resolved + 1 created),
        # while the compliance cert alert stays unchanged with exact same dedupe_key/alert_id/source_sha256/alert_sha256!
        self.assertEqual([c['kind'] for c in r3['created']], ['oauth_token_expired'])
        self.assertEqual(r3['summary']['updated'], 0)
        self.assertEqual(r3['summary']['auto_resolved'], 1)
        self.assertTrue(any(u['alert_id'] == expiring_alert['id'] and u['status'] == 'acknowledged' for u in r3['unchanged']))
        listed_after_tick = self.ops.list(demo=False)['alerts']
        self.assertEqual(len(listed_after_tick), 6)  # 5 prior (1 now resolved) + 1 new oauth_token_expired
        after_tick = next(a for a in listed_after_tick if a['id'] == expiring_alert['id'])
        self.assertEqual(after_tick['status'], 'acknowledged')
        self.assertEqual(after_tick['source_sha256'], orig_sha)
        self.assertEqual(after_tick['alert_sha256'], orig_alert_sha)

        # Also verify OAuth refresh_failed -> P1 oauth_refresh_failed -> auto-resolves on recovery!
        fail_oauth = PlatformOAuthVault(
            self.core,
            self.root / 'sub_oauth',
            clock=self.clock,
            transport=lambda _req: {'status': 503, 'body': {'error': 'temporarily_unavailable'}},
        )
        fail_oauth.configure_connection(
            'amz-fail',
            platform='amazon',
            market='DE',
            client_id=AMZ_CLIENT_ID,
            client_secret=AMZ_CLIENT_SECRET,
            refresh_token=AMZ_REFRESH,
        )
        with self.assertRaisesRegex(ValueError, 'oauth_refresh_failed'):
            fail_oauth.get_access_token('amz-fail')
        fail_alerts = Phase5Alerts(self.core, self.compliance, fail_oauth, self.feishu, ops_alerts=self.ops, clock=self.clock)
        rf_sync = fail_alerts.sync(sources='platform_oauth')
        self.assertEqual([c['kind'] for c in rf_sync['created']], ['oauth_refresh_failed'])
        self.assertEqual(rf_sync['created'][0]['severity'], 'P1')
        # Recovering via reauth auto-resolves the refresh_failed alert.
        fail_oauth.configure_connection(
            'amz-fail',
            platform='amazon',
            market='DE',
            refresh_token=AMZ_REFRESH + '-v2',
            access_token=AMZ_ACCESS,
            access_expires_at=self.clock() + 3600,
        )
        rf_resolved = fail_alerts.sync(sources='platform_oauth')
        self.assertEqual(rf_resolved['summary']['auto_resolved'], 1)

    def test_auto_resolve_on_cert_renewal_expiry_escalation_oauth_reauth_and_source_scoping(self):
        cert_resp = self._seed_expiring_cert(sku='SKU-RENEW-1', expires_at='2026-06-15', key='idem-r1')
        self._seed_oauth_alerts()

        alerts = self._make_alerts()
        s1 = alerts.sync(within_days=30)
        self.assertEqual(s1['summary']['created'], 4)

        # Scoped sync of compliance_vault only must NEVER auto-resolve OAuth alerts!
        scoped = alerts.sync(within_days=30, sources='compliance_vault')
        self.assertEqual(scoped['summary']['auto_resolved'], 0)
        active_now = [a for a in self.ops.list(demo=False)['alerts'] if a['status'] == 'active']
        self.assertEqual(len(active_now), 4)

        # 1. Renew compliance certificate beyond 30-day window -> auto-resolves compliance alert only!
        self.compliance.upsert(
            sku='SKU-RENEW-1',
            market_id='amazon_us',
            cert_type='FCC',
            certificate_ref='FCC-SYNTH-2027-001',
            evidence_sha256=EVIDENCE_SHA,
            issuer='Synthetic Test Lab',
            issued_at='2026-06-05',
            expires_at='2027-06-15',
            confirmed=True,
            idempotency_key='idem-r1-renew',
            expected_record_sha256=cert_resp['item']['record_sha256'],
            as_of_date='2026-06-05',
        )
        s2 = alerts.sync(within_days=30)
        self.assertEqual(s2['summary']['auto_resolved'], 1)
        self.assertEqual(s2['auto_resolved'][0]['source'], 'compliance_vault')

        # 2. Re-authorize revoked TikTok & expired Mercado & refresh Amazon -> auto-resolves all 3 OAuth alerts!
        self.oauth.configure_connection(
            'tt-us-main',
            platform='tiktok',
            market='US',
            refresh_token=TT_REFRESH_2,
            access_token=TT_ACCESS_2,
            access_expires_at=self.clock() + 7200,
        )
        self.oauth.configure_connection(
            'amz-us-main',
            platform='amazon',
            market='US',
            access_token=AMZ_ACCESS,
            access_expires_at=self.clock() + 3600,
        )
        self.oauth.configure_connection(
            'ml-mx-main',
            platform='mercado',
            market='MX',
            access_token=ML_ACCESS,
            access_expires_at=self.clock() + 21600,
        )
        s3 = alerts.sync(within_days=30)
        self.assertEqual(s3['summary']['auto_resolved'], 3)
        self.assertTrue(all(a['status'] == 'resolved' for a in self.ops.list(demo=False)['alerts']))

        with self.core.db() as db:
            auto_audit = db.execute(
                "SELECT COUNT(*) FROM ops_audit WHERE scope=? AND action='auto_resolved'",
                (OPS_SCOPE,),
            ).fetchone()[0]
        self.assertEqual(auto_audit, 4)

        # 3. Escalation: EXPIRING_SOON crosses expiry date -> old EXPIRING_SOON auto-resolves, new P0 EXPIRED created!
        self._seed_expiring_cert(sku='SKU-ESCALATE-1', expires_at='2026-06-10', key='idem-esc-1')
        s_warn = alerts.sync(within_days=30, as_of_date='2026-06-05')
        self.assertEqual(s_warn['summary']['created'], 1)
        self.assertEqual(s_warn['created'][0]['kind'], 'compliance_cert_expiring')
        warn_id = s_warn['created'][0]['alert_id']

        s_exp = alerts.sync(within_days=30, as_of_date='2026-06-12')
        self.assertEqual(s_exp['summary']['created'], 1)
        self.assertEqual(s_exp['created'][0]['kind'], 'compliance_cert_expired')
        self.assertEqual(s_exp['created'][0]['severity'], 'P0')
        self.assertEqual(s_exp['summary']['auto_resolved'], 1)
        self.assertEqual(s_exp['auto_resolved'][0]['alert_id'], warn_id)

        # 4. Recurring revoked state with same dedupe_key reopens cleanly without creating a duplicate row.
        self.oauth.revoke_connection('tt-us-main', reason='revoked_again')
        s_reopen = alerts.sync(within_days=30, as_of_date='2026-06-12')
        self.assertEqual(s_reopen['summary']['reopened'], 1)
        self.assertEqual(s_reopen['summary']['created'], 0)

        # 5. Truncated compliance scan must NEVER falsely auto-resolve open compliance alerts!
        class TruncatedComplianceStub:
            def expiring(self, **_kwargs):
                return {
                    'as_of_date': '2026-06-12',
                    'count': 0,
                    'expired_count': 0,
                    'expiring_soon_count': 0,
                    'truncated': True,
                    'items': [],
                }

        trunc_alerts = Phase5Alerts(
            self.core,
            TruncatedComplianceStub(),
            self.oauth,
            self.feishu,
            ops_alerts=self.ops,
            clock=self.clock,
        )
        t_res = trunc_alerts.sync(within_days=30, sources='compliance_vault')
        self.assertTrue(t_res['compliance_auto_resolve_skipped_due_to_truncation'])
        self.assertEqual(t_res['summary']['auto_resolved'], 0)

    def test_feishu_card_push_gates_idempotency_end_to_end_card_ack_and_uncertain_no_retry(self):
        self._configure_feishu([OWNER_1, OWNER_2])
        self._seed_expiring_cert(sku='SKU-FS-1', expires_at='2026-06-20', key='idem-fs-1')

        pushed_reqs = []

        def ok_stub(req):
            pushed_reqs.append(req)
            return {'outcome': 'sent', 'code': '0', 'message_id': f'om_synth_{len(pushed_reqs)}'}

        alerts = self._make_alerts(feishu_sender=ok_stub)

        # 1. Dry-run by default: push_feishu=False sends 0 Feishu messages.
        dry = alerts.sync(within_days=30, include_cards=True)
        self.assertTrue(dry['dry_run_feishu'])
        self.assertFalse(dry['external_execution_performed'])
        self.assertEqual(len(pushed_reqs), 0)
        self.assertEqual(len(dry['feishu_cards']), 1)

        # 2. push_feishu=True without confirmed=True fails closed!
        with self.assertRaisesRegex(ValueError, 'feishu_push_confirmation_required'):
            alerts.sync(within_days=30, push_feishu=True, confirmed=False)
        self.assertEqual(len(pushed_reqs), 0)

        # 3. Un-allowlisted recipient rejected fail-closed!
        with self.assertRaisesRegex(ValueError, 'feishu_recipient_not_allowed'):
            alerts.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=['ou_unlisted_attacker'])
        self.assertEqual(len(pushed_reqs), 0)

        # 4. Confirmed push sends ONCE to OWNER_1 and persists card binding in feishu_longconn_cards!
        live = alerts.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=[OWNER_1])
        self.assertFalse(live['dry_run_feishu'])
        self.assertTrue(live['external_execution_performed'])
        self.assertEqual(live['summary']['feishu_pushed'], 1)
        self.assertEqual(len(pushed_reqs), 1)
        self.assertEqual(pushed_reqs[0]['recipient_open_id'], OWNER_1)
        self.assertEqual(pushed_reqs[0]['msg_type'], 'interactive')

        ops_row = self.ops.list(demo=False)['alerts'][0]
        self.assertEqual(ops_row['delivery'], 'feishu_card_pushed')

        # 5. Repeated confirmed sync for same dedupe_key & recipient -> 0 duplicate pushes!
        live_repeat = alerts.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=[OWNER_1])
        self.assertEqual(live_repeat['summary']['feishu_pushed'], 0)
        self.assertEqual(live_repeat['summary']['feishu_skipped'], 1)
        self.assertEqual(live_repeat['feishu_deliveries'][0]['status'], 'skipped_already_sent')
        self.assertEqual(len(pushed_reqs), 1)

        # 6. End-to-end Feishu card click verifies expected_sha256 + binding_sha256 and acknowledges ops_alerts!
        button_value = pushed_reqs[0]['card']['elements'][2]['actions'][0]['value']
        card_cb = self.feishu.handle_card_action({
            'header': {'event_id': 'evt_p5_ack_001', 'event_type': 'card.action.trigger', 'token': FS_VERIFY_TOKEN},
            'event': {
                'operator': {'open_id': OWNER_1},
                'action': {'value': button_value},
            },
        })
        self.assertTrue(card_cb['ok'])
        self.assertTrue(card_cb['handler_invoked'])
        self.assertEqual(card_cb['handler_result']['status'], 'acknowledged')
        self.assertEqual(self.ops.list(demo=False)['alerts'][0]['status'], 'acknowledged')

        # Already acknowledged alert is skipped even for a second recipient (no unnecessary Feishu ping).
        after_ack = alerts.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=[OWNER_2])
        self.assertEqual(after_ack['summary']['feishu_pushed'], 0)
        self.assertEqual(after_ack['feishu_deliveries'][0]['status'], 'skipped_acknowledged')

        # 7. Missing lark_oapi SDK with default sender -> explicit dependency_missing, zero claims poisoned.
        self._seed_expiring_cert(sku='SKU-FS-SDK', expires_at='2026-06-18', key='idem-fs-sdk')
        default_sender_alerts = self._make_alerts(feishu_sender=None)
        dep_res = default_sender_alerts.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=[OWNER_1])
        self.assertEqual(dep_res['summary']['feishu_pushed'], 0)
        dep_statuses = [d['status'] for d in dep_res['feishu_deliveries'] if d['alert_id'] != ops_row['id']]
        self.assertEqual(dep_statuses, ['dependency_missing'])

        # 8. Uncertain/timeout push is NEVER auto-retried on subsequent syncs!
        timeout_calls = []

        def flaky_stub(req):
            timeout_calls.append(req)
            raise TimeoutError('network dropped mid-flight')

        flaky_alerts = self._make_alerts(feishu_sender=flaky_stub)
        u1 = flaky_alerts.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=[OWNER_1])
        self.assertEqual(u1['summary']['feishu_uncertain'], 1)
        self.assertEqual(len(timeout_calls), 1)
        u2 = flaky_alerts.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=[OWNER_1])
        self.assertEqual(u2['summary']['feishu_uncertain'], 0)
        self.assertEqual(u2['summary']['feishu_pushed'], 0)
        self.assertEqual(len(timeout_calls), 1)
        self.assertTrue(any(d['status'] == 'skipped_uncertain_no_auto_retry' for d in u2['feishu_deliveries']))

    def test_concurrency_parallel_syncs_zero_duplicate_alerts_and_single_feishu_push(self):
        self._configure_feishu([OWNER_1])
        self._seed_expiring_cert(sku='SKU-RACE-1', expires_at='2026-06-19', key='idem-race-1')
        self._seed_oauth_alerts()

        # Part A: 4 parallel threads on the SAME Phase5Alerts instance behind Barrier(4).
        push_lock = threading.Lock()
        push_events = []

        def slow_stub(req):
            threading.Event().wait(0.05)
            with push_lock:
                push_events.append((req['dedupe_key'], req['recipient_open_id']))
            return {'outcome': 'sent', 'code': '0', 'message_id': f'om_race_{len(push_events)}'}

        alerts = self._make_alerts(feishu_sender=slow_stub)
        barrier_a = threading.Barrier(4)

        def worker_a(_):
            barrier_a.wait(timeout=5.0)
            return alerts.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=[OWNER_1])

        with ThreadPoolExecutor(max_workers=4) as pool:
            results_a = list(pool.map(worker_a, range(4)))

        self.assertEqual(sum(r['summary']['created'] for r in results_a), 4)
        self.assertEqual(sum(r['summary']['feishu_pushed'] for r in results_a), 4)
        self.assertEqual(len(push_events), 4)
        self.assertEqual(len(set(push_events)), 4)

        with self.core.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ops_alerts WHERE scope=?', (OPS_SCOPE,)).fetchone()[0], 4)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM ops_audit WHERE scope=? AND action='created'", (OPS_SCOPE,)).fetchone()[0],
                4,
            )
            self.assertEqual(db.execute('SELECT COUNT(*) FROM phase5_alert_deliveries').fetchone()[0], 4)

        # Part B: 2 parallel threads on TWO SEPARATE Phase5Alerts instances sharing the same SQLite DB!
        self._seed_expiring_cert(sku='SKU-RACE-2', market_id='amazon_eu', cert_type='CE_UKCA', expires_at='2026-06-17', key='idem-race-2')
        inst_1 = self._make_alerts(feishu_sender=slow_stub)
        inst_2 = self._make_alerts(feishu_sender=slow_stub)
        barrier_b = threading.Barrier(2)

        def worker_b(inst):
            barrier_b.wait(timeout=5.0)
            return inst.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=[OWNER_1])

        with ThreadPoolExecutor(max_workers=2) as pool:
            results_b = list(pool.map(worker_b, [inst_1, inst_2]))

        self.assertEqual(sum(r['summary']['created'] for r in results_b), 1)
        self.assertEqual(sum(r['summary']['feishu_pushed'] for r in results_b), 1)
        self.assertEqual(len(push_events), 5)
        self.assertEqual(len(set(push_events)), 5)
        with self.core.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ops_alerts WHERE scope=?', (OPS_SCOPE,)).fetchone()[0], 5)

    def test_zero_secrets_or_host_paths_in_alerts_cards_exports_and_raw_sqlite_bytes(self):
        self._configure_feishu([OWNER_1])
        self._seed_expiring_cert(sku='SKU-SEC-1', expires_at='2026-06-18', key='idem-sec-1')
        self._seed_oauth_alerts()

        oauth_status = self.oauth.status(include_audit=False)
        fps = {
            fp
            for c in oauth_status['connections']
            for fp in (c.get('access_token_fingerprint'), c.get('refresh_token_fingerprint'))
            if fp
        }
        self.assertTrue(fps)

        captured_cards = []

        def leaking_code_stub(req):
            captured_cards.append(req)
            # Even if a faulty transport echoes secrets inside error code, Phase5Alerts must reject/sanitize it!
            if req['alert_id'].endswith('0'):
                return {'outcome': 'rejected', 'code': f'err {FS_APP_SECRET} {AMZ_CLIENT_SECRET}'}
            return {'outcome': 'sent', 'code': '0', 'message_id': f'om_sec_{len(captured_cards)}'}

        alerts = self._make_alerts(feishu_sender=leaking_code_stub)
        prev_json = json.dumps(alerts.preview(within_days=30, include_cards=True), ensure_ascii=False)
        sync_json = json.dumps(
            alerts.sync(within_days=30, push_feishu=True, confirmed=True, recipient_open_ids=[OWNER_1], include_cards=True),
            ensure_ascii=False,
        )
        cards_json = json.dumps(captured_cards, ensure_ascii=False)
        ops_list_json = json.dumps(self.ops.list(demo=False), ensure_ascii=False)
        ops_export_json = self.ops.export(demo=False)['content']

        secret_canaries = (
            AMZ_CLIENT_ID,
            AMZ_CLIENT_SECRET,
            AMZ_REFRESH,
            AMZ_ACCESS,
            ML_CLIENT_ID,
            ML_CLIENT_SECRET,
            ML_REFRESH,
            ML_ACCESS,
            TT_APP_KEY,
            TT_APP_SECRET,
            TT_REFRESH_1,
            FS_APP_SECRET,
            FS_ENCRYPT_KEY,
            FS_VERIFY_TOKEN,
            str(self.root),
        )
        for blob_name, blob in (
            ('preview', prev_json),
            ('sync', sync_json),
            ('cards', cards_json),
            ('ops_list', ops_list_json),
            ('ops_export', ops_export_json),
        ):
            for secret in secret_canaries:
                self.assertNotIn(secret, blob, f'leaked {secret!r} in {blob_name}')

        # Feishu card payloads must not expose even token fingerprints.
        for fp in fps:
            self.assertNotIn(fp, cards_json)

        # Flush SQLite WAL and scan EVERY raw byte of the SQLite database & WAL files!
        with self.core.db() as db:
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        raw_bytes = self.db_path.read_bytes()
        wal_path = Path(str(self.db_path) + '-wal')
        if wal_path.exists():
            raw_bytes += wal_path.read_bytes()
        for secret in secret_canaries:
            self.assertNotIn(secret.encode('utf-8'), raw_bytes)

    def test_mcp_tool_specs_annotations_definitions_and_input_validation(self):
        names = [spec['name'] for spec in TOOL_SPECS]
        self.assertEqual(names, ['commerce_phase5_alerts_preview', 'commerce_phase5_alerts_sync'])
        self.assertEqual(READ_ONLY, frozenset({'commerce_phase5_alerts_preview'}))
        self.assertEqual(MCP_ANNOTATIONS['commerce_phase5_alerts_preview'], {
            'readOnlyHint': True,
            'destructiveHint': False,
            'openWorldHint': False,
        })
        self.assertEqual(MCP_ANNOTATIONS['commerce_phase5_alerts_sync'], {
            'readOnlyHint': False,
            'destructiveHint': False,
            'openWorldHint': True,
        })

        # definitions() deep-copy isolation.
        d1 = definitions()
        self.assertEqual(len(d1), 2)
        d1[0][2]['properties']['sources']['enum'].append('mutated')
        self.assertNotIn('mutated', TOOL_SPECS[0]['input_schema']['properties']['sources']['enum'])

        def fake_schema(props=None, req=None):
            return {'type': 'object', 'properties': props or {}, 'required': req or [], 'additionalProperties': False}

        d2 = definitions(fake_schema, {'type': 'string'})
        self.assertEqual([t[0] for t in d2], names)

        alerts = self._make_alerts()
        self.assertEqual(alerts.invoke('commerce_phase5_alerts_preview', {})['schema'], SCHEMA_PREVIEW)
        self.assertEqual(alerts.invoke('commerce_phase5_alerts_sync', {})['schema'], SCHEMA_SYNC)

        with self.assertRaisesRegex(ValueError, 'unknown_tool'):
            alerts.invoke('commerce_phase5_alerts_delete', {})
        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            alerts.invoke('commerce_phase5_alerts_preview', {'unknown': 1})
        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            alerts.invoke('commerce_phase5_alerts_sync', {'unknown': 1})
        with self.assertRaisesRegex(ValueError, 'invalid_within_days'):
            alerts.preview(within_days=True)
        with self.assertRaisesRegex(ValueError, 'invalid_within_days'):
            alerts.preview(within_days=-1)
        with self.assertRaisesRegex(ValueError, 'invalid_sources'):
            alerts.preview(sources='unknown_source')
        with self.assertRaisesRegex(ValueError, 'invalid_as_of_date'):
            alerts.preview(as_of_date='2026-02-30')
        with self.assertRaisesRegex(ValueError, 'invalid_limit'):
            alerts.preview(limit=0)
        with self.assertRaisesRegex(ValueError, 'invalid_recipient_open_ids'):
            alerts.sync(recipient_open_ids=[])
        with self.assertRaisesRegex(ValueError, 'invalid_push_feishu'):
            alerts.sync(push_feishu='yes')

    def test_verifier_regressions_oauth_vault_configured_toctou_serialization_and_within_days_auto_resolve(self):
        # 1. sources.platform_oauth.vault_configured matches PlatformOAuthVault.status()['vault_present'].
        alerts = self._make_alerts()
        self.assertFalse(alerts.preview()['sources']['platform_oauth']['vault_configured'])
        self.assertFalse(alerts.sync()['sources']['platform_oauth']['vault_configured'])
        self._seed_oauth_alerts()
        self.assertTrue(self.oauth.status(include_audit=False)['vault_present'])
        self.assertTrue(alerts.preview()['sources']['platform_oauth']['vault_configured'])
        self.assertTrue(alerts.sync()['sources']['platform_oauth']['vault_configured'])

        # 2. Narrower within_days=7 scan must NOT falsely auto-resolve a within_days=30 compliance_cert_expiring alert,
        #    while compliance_cert_expired STILL auto-resolves under within_days=7 once renewed!
        cert_15d = self._seed_expiring_cert(sku='SKU-WIN-15D', expires_at='2026-06-20', key='idem-win-15d')
        cert_exp = self._seed_expiring_cert(
            sku='SKU-WIN-EXP', market_id='amazon_eu', cert_type='CE_UKCA', expires_at='2026-06-01', key='idem-win-exp'
        )
        s30 = alerts.sync(within_days=30, sources='compliance_vault')
        self.assertEqual(s30['summary']['created'], 2)
        expiring_id = next(c['alert_id'] for c in s30['created'] if c['kind'] == 'compliance_cert_expiring')
        expired_id = next(c['alert_id'] for c in s30['created'] if c['kind'] == 'compliance_cert_expired')

        # Preview & sync with narrower within_days=7: 0 false auto-resolves!
        p7 = alerts.preview(within_days=7, sources='compliance_vault')
        self.assertEqual(p7['would_auto_resolve'], [])
        s7 = alerts.sync(within_days=7, sources='compliance_vault')
        self.assertEqual(s7['summary']['auto_resolved'], 0)
        by_id = {a['id']: a for a in self.ops.list(demo=False)['alerts']}
        self.assertEqual(by_id[expiring_id]['status'], 'active')
        self.assertEqual(by_id[expired_id]['status'], 'active')

        # Renew expired cert -> within_days=7 auto-resolves ONLY the expired cert; 15d expiring alert stays active!
        self.compliance.upsert(
            sku='SKU-WIN-EXP',
            market_id='amazon_eu',
            cert_type='CE_UKCA',
            certificate_ref='CE-SYNTH-2027-001',
            evidence_sha256=EVIDENCE_SHA,
            issuer='Synthetic Test Lab',
            issued_at='2026-06-05',
            expires_at='2027-06-01',
            confirmed=True,
            idempotency_key='idem-win-exp-renew',
            expected_record_sha256=cert_exp['item']['record_sha256'],
            as_of_date='2026-06-05',
        )
        p7_after = alerts.preview(within_days=7, sources='compliance_vault')
        self.assertEqual([x['alert_id'] for x in p7_after['would_auto_resolve']], [expired_id])
        s7_after = alerts.sync(within_days=7, sources='compliance_vault')
        self.assertEqual([x['alert_id'] for x in s7_after['auto_resolved']], [expired_id])
        by_id_2 = {a['id']: a for a in self.ops.list(demo=False)['alerts']}
        self.assertEqual(by_id_2[expired_id]['status'], 'resolved')
        self.assertEqual(by_id_2[expiring_id]['status'], 'active')

        # Renew 15d cert -> within_days=30 auto-resolves it cleanly.
        self.compliance.upsert(
            sku='SKU-WIN-15D',
            market_id='amazon_us',
            cert_type='FCC',
            certificate_ref='FCC-SYNTH-2027-015',
            evidence_sha256=EVIDENCE_SHA,
            issuer='Synthetic Test Lab',
            issued_at='2026-06-05',
            expires_at='2027-06-20',
            confirmed=True,
            idempotency_key='idem-win-15d-renew',
            expected_record_sha256=cert_15d['item']['record_sha256'],
            as_of_date='2026-06-05',
        )
        s30_after = alerts.sync(within_days=30, sources='compliance_vault')
        self.assertEqual([x['alert_id'] for x in s30_after['auto_resolved']], [expiring_id])

        # 3. TOCTOU race guard: _collect_candidates runs inside _sync_lock so a queued sync never applies
        #    a stale pre-renewal snapshot after an earlier sync auto-resolved the alert!
        toctou_cert = self._seed_expiring_cert(sku='SKU-TOCTOU-1', expires_at='2026-06-15', key='idem-toctou-1')
        s_init = alerts.sync(within_days=30, sources='compliance_vault')
        toctou_alert_id = s_init['created'][0]['alert_id']

        in_collect = 0
        max_in_collect = 0
        collect_counter_lock = threading.Lock()
        first_entered = threading.Event()
        release_first = threading.Event()
        orig_expiring = self.compliance.expiring

        class SerializedProbeVault:
            def expiring(self_inner, **kwargs):
                nonlocal in_collect, max_in_collect
                with collect_counter_lock:
                    in_collect += 1
                    if in_collect > max_in_collect:
                        max_in_collect = in_collect
                try:
                    if not first_entered.is_set():
                        first_entered.set()
                        release_first.wait(timeout=3.0)
                    return orig_expiring(**kwargs)
                finally:
                    with collect_counter_lock:
                        in_collect -= 1

        probe_alerts = Phase5Alerts(
            self.core,
            SerializedProbeVault(),
            self.oauth,
            self.feishu,
            ops_alerts=self.ops,
            clock=self.clock,
        )

        # Renew cert while Thread 1 is blocked inside _sync_lock / _collect_candidates;
        # Thread 2 starts concurrently, waits on _sync_lock, and must observe the post-renewal state!
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut1 = pool.submit(probe_alerts.sync, within_days=30, sources='compliance_vault')
            self.assertTrue(first_entered.wait(timeout=2.0))
            fut2 = pool.submit(probe_alerts.sync, within_days=30, sources='compliance_vault')
            threading.Event().wait(0.03)
            self.compliance.upsert(
                sku='SKU-TOCTOU-1',
                market_id='amazon_us',
                cert_type='FCC',
                certificate_ref='FCC-SYNTH-2027-TOCTOU',
                evidence_sha256=EVIDENCE_SHA,
                issuer='Synthetic Test Lab',
                issued_at='2026-06-05',
                expires_at='2027-06-15',
                confirmed=True,
                idempotency_key='idem-toctou-renew',
                expected_record_sha256=toctou_cert['item']['record_sha256'],
                as_of_date='2026-06-05',
            )
            release_first.set()
            res1 = fut1.result(timeout=3.0)
            res2 = fut2.result(timeout=3.0)

        self.assertEqual(max_in_collect, 1)
        self.assertEqual(res1['summary']['reopened'] + res2['summary']['reopened'], 0)
        self.assertEqual(res1['summary']['auto_resolved'] + res2['summary']['auto_resolved'], 1)
        final_toctou = next(a for a in self.ops.list(demo=False)['alerts'] if a['id'] == toctou_alert_id)
        self.assertEqual(final_toctou['status'], 'resolved')


if __name__ == '__main__':
    unittest.main()
