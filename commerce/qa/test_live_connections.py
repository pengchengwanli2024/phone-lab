"""Synthetic read-only connector/outbox tests; no real keys, accounts or messages."""
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import hashlib
import io
import json
from pathlib import Path
import stat
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from commerce_core import Core
from live_connections import LiveConnections, now
from research import canonical, digest
import ozon_reader
import feishu_sender

SECRET='synthetic-key-never-used-on-network'
HOOK='https://open.feishu.cn/open-apis/bot/v2/hook/00000000-0000-0000-0000-000000000000'


def raw_order(posting='SYN-1',status='awaiting_packaging'):
    return {'posting_number':posting,'status':status,'products':[{'sku':123,'offer_id':'SYN-SKU','quantity':2,'name':'Synthetic item'}],
            'in_process_at':now(),'delivery_method':{'warehouse_id':42},'customer':{'name':'SYNTHETIC-CANARY-NOT-RETAINED'}}


def batch(kind, value=10, posting='SYN-1', status='awaiting_packaging'):
    records=[ozon_reader.order_projection(raw_order(posting,status),'OGL')] if kind=='orders' else [ozon_reader.stock_projection({'product_id':10,'offer_id':'SYN-SKU','stocks':[{'type':'fbs','present':value,'reserved':1,'sku':123}]})]
    return {'kind':kind,'records':records,'evidence':[{'endpoint':ozon_reader.ENDPOINTS['OGL'] if kind=='orders' else ozon_reader.ENDPOINTS['stock'],'response_sha256':'a'*64,'received_at':now(),'page':0,'count':1}],'observed_at':now(),'complete':True,'privacy':'projected_fields_only_no_buyer_identity','coverage_days':30 if kind=='orders' else None}


class Live(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.app=LiveConnections(Core(self.root/'db.sqlite'),self.root)

    def tearDown(self):self.temp.cleanup()

    def configure(self):return self.app.configure({'fulfillment_modes':['OGL'],'ozon_client_id':'123456','ozon_api_key':SECRET})
    def test_evidence_export_preserves_source_without_secrets_or_buyer_identity(self):
        self.configure();self.publish('orders');self.publish('stock')
        result=self.app.export_evidence();document=json.loads(result['content'])
        self.assertEqual(document['schema'],'ozon-live-evidence-v1')
        self.assertEqual(document['scope']['modes'],['OGL'])
        for item in document['snapshots'].values():self.assertEqual(hashlib.sha256(json.dumps(item['data'],ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest(),item['sha256'])
        for private in (SECRET,'SYNTHETIC-CANARY-NOT-RETAINED','123456'):self.assertNotIn(private,result['content'])
        self.assertIn('发货单号',result['content']);self.assertIn('response_sha256',result['content'])
    def test_scope_review_aggregates_both_snapshots_without_order_or_buyer_identity(self):
        self.configure()
        config=self.app.config();orders=batch('orders');orders['records'].append(dict(orders['records'][0]))
        self.app._publish(config['connection_id'],'orders',orders,config,False)
        self.publish('stock')
        result=self.app.scope_review();document=json.loads(result['content'])
        self.assertEqual(result['filename'],'ozon-live-scope-review.json')
        self.assertEqual(document['schema'],'ozon-live-scope-review-v1')
        self.assertFalse(document['external_execution_allowed'])
        order_scope=document['scope']['orders'];stock_scope=document['scope']['stock']
        self.assertEqual((order_scope['raw_record_count'],order_scope['unique_posting_count'],order_scope['duplicate_record_count']),(2,1,1))
        self.assertEqual(order_scope['statuses'],[{'raw':'awaiting_packaging','zh':'待备货','count':1}])
        self.assertEqual(order_scope['sku_quantities'],[{'sku':'SYN-SKU','quantity':2}])
        self.assertEqual(stock_scope['product_count'],1)
        self.assertEqual(stock_scope['candidates']['present']['total'],10)
        self.assertEqual(stock_scope['candidates']['reserved']['total'],1)
        self.assertEqual(stock_scope['candidates']['present_minus_reserved']['total'],9)
        self.assertEqual(stock_scope['groups'],[{'sku':'SYN-SKU','fulfillment_type':'fbs','present':10,'reserved':1,'present_minus_reserved':9}])
        self.assertFalse(document['confirmations']['orders']['confirmed'])
        self.assertEqual(document['confirmations']['stock']['basis'],'unconfirmed')
        for private in (SECRET,'123456','SYN-1','SYNTHETIC-CANARY-NOT-RETAINED','Synthetic item'):
            self.assertNotIn(private,result['content'])
        self.assertIn('核对包不替操作者确认',result['content'])
    def test_scope_review_requires_both_complete_snapshots(self):
        self.configure();self.publish('orders')
        with self.assertRaisesRegex(ValueError,'live_scope_snapshots_required'):
            self.app.scope_review()

    def test_scope_review_reports_only_the_window_used_on_every_order_page(self):
        self.configure()
        self.app.configure({'lookback_days': 14, 'fulfillment_modes': ['OGL', 'FBO']})
        self.publish('stock')
        config = self.app.config()
        window = {'since': '2026-11-01T06:00:00+00:00', 'to': '2026-11-15T06:00:00+00:00'}
        orders = batch('orders')
        orders['coverage_days'] = 14
        from_active_source = {'endpoint': ozon_reader.ENDPOINTS['FBO'], 'page': 0}
        orders['evidence'].append(from_active_source)

        def read_window():
            self.app._publish(config['connection_id'], 'orders', orders, config, False)
            report = json.loads(self.app.scope_review()['content'])
            self.assertIn('14 天', report['decisions_required'][0]['question'])
            self.assertIn('OGL、FBO', report['decisions_required'][0]['question'])
            return report['scope']['orders']['request_window']

        self.assertIsNone(read_window())
        first, last = orders['evidence']
        first['request'] = {'filter': window}
        self.assertIsNone(read_window())
        last['request'] = {'filter': {**window, 'to': '2026-11-14T06:00:00+00:00'}}
        self.assertIsNone(read_window())
        last['request'] = {'filter': dict(window)}
        self.assertEqual(read_window(), window)
    def publish(self, kind, **kwargs):
        config=self.app.config();self.app._publish(config['connection_id'],kind,batch(kind,**kwargs),config,self.app.snapshot(config['connection_id'],kind) is not None)
    def enable(self):
        self.configure();self.publish('orders');self.publish('stock')
        self.app.configure({'orders_scope_confirmed':True,'stock_basis':'present_minus_reserved','basis_confirmed':True,
                            'feishu_webhook':HOOK,'feishu_target_label':'Synthetic group','feishu_signing_secret':'synthetic-sign'})
        with patch('feishu_sender.send',return_value={'outcome':'confirmed','code':'0'}):self.assertEqual(self.app.test_feishu()['status'],'sent')
        self.app.configure({'feishu_received_confirmed':True,'notifications_enabled':True})
    def confirm_current_orders(self):
        status=self.app.status();self.app.configure({'orders_scope_confirmed':True,'expected_orders_sha256':status['orders']['sha256']})

    def test_private_config_no_secret_echo_and_initial_state(self):
        self.assertFalse(self.app.status()['configured'])
        result=self.configure();self.assertTrue(result['configured']);self.assertEqual(result['fulfillment_modes'],['OGL'])
        self.assertNotIn(SECRET,json.dumps(result));self.assertNotIn('123456',json.dumps(result))
        self.assertEqual(stat.S_IMODE(self.app.path.stat().st_mode),0o600)
        self.app.configure({'ozon_api_key':''});self.assertEqual(self.app.config()['ozon_api_key'],SECRET)

    def test_baseline_review_and_feishu_receipt_gates(self):
        self.configure()
        for fields in [{'sync_enabled':True},{'orders_scope_confirmed':True},{'stock_basis':'present_minus_reserved','basis_confirmed':True},{'notifications_enabled':True}]:
            with self.assertRaises(ValueError):self.app.configure(fields)
        self.publish('orders');self.publish('stock')
        self.app.configure({'orders_scope_confirmed':True,'stock_basis':'present_minus_reserved','basis_confirmed':True})
        self.assertEqual(self.app.inventory_rows()[0]['available'],9)
        self.assertNotIn('SYNTHETIC-CANARY',json.dumps(self.app.order_rows()))

    def test_scope_review_requires_fresh_intact_snapshot_and_current_displayed_hash(self):
        self.configure();self.publish('orders');self.publish('stock');config=self.app.config()
        with self.app.core.db()as db:db.execute("UPDATE live_snapshots SET observed='2000-01-01T00:00:00+00:00'")
        for values in ({'orders_scope_confirmed':True},{'stock_basis':'present_minus_reserved','basis_confirmed':True}):
            with self.assertRaisesRegex(ValueError,'live_review_snapshot_stale'):self.app.configure(values)
        self.publish('orders');self.publish('stock');s=self.app.status()
        for values in ({'orders_scope_confirmed':True,'expected_orders_sha256':'f'*64},{'stock_basis':'present_minus_reserved','basis_confirmed':True,'expected_stock_sha256':'f'*64}):
            with self.assertRaisesRegex(ValueError,'live_review_snapshot_changed'):self.app.configure(values)
        self.app.configure({'orders_scope_confirmed':True,'expected_orders_sha256':s['orders']['sha256'],'stock_basis':'present_minus_reserved','basis_confirmed':True,'expected_stock_sha256':s['stock']['sha256']})
        before=self.app.config();self.app.configure({'lookback_days':31})
        after=self.app.config();self.assertFalse(after['orders_scope_confirmed']);self.assertFalse(after['sync_enabled']);self.assertFalse(after['notifications_enabled']);self.assertEqual(after['stock_basis'],before['stock_basis'])
        with self.assertRaisesRegex(ValueError,'live_orders_window_changed_sync_first'):self.app.configure({'orders_scope_confirmed':True})
        self.assertEqual(after['ozon_api_key'],config['ozon_api_key']);self.assertNotIn('expected_stock_sha256',after)

    def test_readonly_refresh_keeps_scope_and_inventory_unconfirmed(self):
        self.configure();self.publish('orders');self.publish('stock')
        result=self.app.configure({'sync_enabled':True})
        self.assertTrue(result['sync_enabled'])
        self.assertFalse(result['orders_scope_confirmed'])
        self.assertEqual(result['stock_basis'],'unconfirmed')
        self.assertIsNone(self.app.inventory_rows()[0]['available'])
        self.publish('orders',posting='SYN-NEW-READONLY')
        with patch('feishu_sender.send')as send:
            self.assertEqual(self.app.dispatch()['status'],'disabled')
            send.assert_not_called()
        with self.app.core.db()as db:self.assertEqual(db.execute('SELECT count(*)FROM live_outbox').fetchone()[0],0)

    def test_routine_snapshot_keeps_policy_and_structural_drift_blocks_notifications(self):
        self.enable()
        before=self.app.status()
        self.assertTrue(before['orders_scope_confirmed']);self.assertTrue(before['stock_basis_review_current']);self.assertTrue(before['notifications_enabled'])
        old_orders=before['orders_scope_review_snapshot']
        # Routine new order under the same confirmed policy keeps confirmation & dispatches Feishu alert!
        self.publish('orders',posting='SYN-NEW-SNAPSHOT')
        routine=self.app.status()
        self.assertTrue(routine['orders_scope_confirmed'])
        self.assertTrue(routine['orders_scope_review_current'])
        self.assertEqual(routine['orders_scope_review_snapshot'],old_orders)
        self.assertTrue(routine['notifications_enabled'])
        listed = self.app.workbench('commerce_orders_list', {'store_id': 'ozon-live'})
        self.assertEqual([order['id'] for order in listed['orders']], ['SYN-NEW-SNAPSHOT'])
        self.assertTrue(listed['scope_confirmed'])
        self.assertEqual(self.app.alerts()['alerts'][0]['delivery'], 'feishu_enabled')
        with patch('feishu_sender.send',return_value={'outcome':'confirmed','code':'0'})as send:
            result=self.app.dispatch();self.assertEqual(result['status'],'sent');send.assert_called_once()
        # Structural drift (coverage_days changes unexpectedly) MUST withdraw review and block notifications.
        drifted=batch('orders',posting='SYN-DRIFT-SNAPSHOT');drifted['coverage_days']=14
        cfg=self.app.config();self.app._publish(cfg['connection_id'],'orders',drifted,cfg,True)
        changed=self.app.status()
        self.assertFalse(changed['orders_scope_confirmed'])
        self.assertFalse(changed['orders_scope_review_current'])
        self.assertFalse(changed['notifications_enabled'])
        self.assertEqual(self.app.alerts()['connection']['notification'], 'not_enabled')
        with patch('feishu_sender.send')as send:
            result=self.app.dispatch();self.assertEqual((result['status'],result['code']),('disabled','scope_review_stale'));send.assert_not_called()
        # Re-confirming on restored matching window re-enables notifications.
        self.publish('orders',posting='SYN-RESTORED')
        self.confirm_current_orders()
        current=self.app.status()
        self.assertTrue(current['orders_scope_confirmed']);self.assertTrue(current['notifications_enabled'])
        self.assertTrue(self.app.workbench('commerce_orders_list', {'store_id': 'ozon-live'})['scope_confirmed'])
        self.assertEqual(self.app.alerts()['alerts'][0]['delivery'], 'feishu_enabled')
        other = {'store_id': 'other-store'}
        listed = self.app.workbench('commerce_orders_list', other)
        inventory = self.app.workbench('commerce_products_list', other)
        self.assertEqual((listed['orders'], listed['data_source'], listed['observed_at'], listed['scope_confirmed']),
                         ([], 'not_connected', None, False))
        self.assertEqual((inventory['products'], inventory['data_source'], inventory['stock_basis']),
                         ([], 'not_connected', 'unconfirmed'))

    def test_financial_data_projection_exposes_exact_amount_and_currency(self):
        self.configure()
        raw = raw_order('SYN-FIN-1')
        raw['financial_data'] = {'products': [{'product_id': 123, 'price': 1490.5, 'currency_code': 'RUB', 'payout': 1120.25, 'commission_amount': -370.25}]}
        projected = ozon_reader.order_projection(raw, 'OGL')
        self.assertEqual(projected['amount'], '2981.0')
        self.assertEqual(projected['currency'], 'RUB')
        self.assertEqual(projected['payout_total'], '1120.25')
        self.assertEqual(projected['commission_total'], '-370.25')
        self.assertTrue(projected['financial_data_present'])
        cfg = self.app.config()
        b = batch('orders'); b['records'] = [projected]
        self.app._publish(cfg['connection_id'], 'orders', b, cfg, False)
        listed = self.app.workbench('commerce_orders_list', {'store_id': 'ozon-live'})
        self.assertEqual(listed['orders'][0]['amount'], '2981.0')
        self.assertEqual(listed['orders'][0]['currency'], 'RUB')

    def test_initial_sync_and_duplicate_orders_do_not_spam(self):
        self.enable()
        with self.app.core.db()as db:self.assertEqual(db.execute("SELECT count(*) FROM live_outbox WHERE event_key LIKE 'order:%'").fetchone()[0],0)
        self.publish('orders',posting='SYN-NEW');self.publish('orders',posting='SYN-NEW')
        with self.app.core.db()as db:self.assertEqual(db.execute("SELECT count(*) FROM live_outbox WHERE event_key LIKE 'order:%'").fetchone()[0],1)

    def test_unknown_delivery_never_retried_and_restart_preserves_it(self):
        self.enable();self.publish('orders',posting='SYN-NEW');self.confirm_current_orders()
        with patch('feishu_sender.send',return_value={'outcome':'uncertain','code':'synthetic_timeout'})as send:
            self.assertEqual(self.app.dispatch()['status'],'unknown');self.app.dispatch();self.assertEqual(send.call_count,1)
        restored=LiveConnections(self.app.core,self.root)
        self.assertTrue(any(row['status']=='unknown'for row in restored.status()['outbox']))

    def test_dispatch_checks_review_after_waiting_for_the_snapshot_transaction(self):
        self.enable()
        self.publish('orders', posting='SYN-RACE')
        self.confirm_current_orders()
        connection = self.app.config()['connection_id']
        newer = batch('orders', posting='SYN-RACE', status='awaiting_dispatch')
        newer['coverage_days'] = 14
        payload = canonical(newer)
        claim_waiting = threading.Event()
        original_db = self.app.core.db

        @contextmanager
        def trace_begin():
            with original_db() as db:
                db.set_trace_callback(
                    lambda sql: claim_waiting.set() if sql == 'BEGIN IMMEDIATE' else None
                )
                yield db

        with patch.object(self.app.core, 'db', trace_begin), \
                patch('feishu_sender.send', return_value={'outcome': 'confirmed', 'code': '0'}) as send:
            with ThreadPoolExecutor(1) as worker, closing(sqlite3.connect(self.app.core.path)) as writer:
                writer.execute('BEGIN IMMEDIATE')
                writer.execute('INSERT INTO live_snapshots VALUES (?,?,?,?,?,?)',
                               ('synthetic-new-snapshot', connection, 'orders', payload, digest(payload), newer['observed_at']))
                writer.execute('UPDATE live_latest SET snapshot=? WHERE connection=? AND kind=?',
                               ('synthetic-new-snapshot', connection, 'orders'))
                attempt = worker.submit(self.app.dispatch)
                try:
                    self.assertTrue(claim_waiting.wait(3))
                finally:
                    writer.commit()
                self.assertEqual(attempt.result(timeout=5), {'status': 'disabled', 'code': 'scope_review_stale'})
            send.assert_not_called()
        with self.app.core.db() as db:
            self.assertEqual(db.execute("SELECT status FROM live_outbox WHERE event_key LIKE 'order:%'").fetchone(), ('pending',))
        # Restoring matching policy window + re-confirming dispatches cleanly.
        aligned = batch('orders', posting='SYN-RACE', status='awaiting_dispatch')
        aligned_payload = canonical(aligned)
        self.app._publish(connection, 'orders', aligned, self.app.config(), False)
        self.confirm_current_orders()
        with patch('feishu_sender.send', return_value={'outcome': 'confirmed', 'code': '0'}) as send:
            result = self.app.dispatch()
        self.assertEqual(result['status'], 'sent')
        self.assertIn('awaiting_dispatch', send.call_args.args[2])
        with self.app.core.db() as db:
            receipt = json.loads(db.execute('SELECT receipt FROM live_outbox WHERE id=?', (result['id'],)).fetchone()[0])
        self.assertEqual(receipt['source_snapshot_sha256'], digest(aligned_payload))

    def test_automatic_dispatch_leaves_old_pending_test_messages_unclaimed(self):
        self.enable()
        config = self.app.config()
        with self.app.core.db() as db:
            db.execute('INSERT INTO live_outbox VALUES (?,?,?,?,?,?,?,?,?)',
                       ('old-test', 'test:old-test', config['connection_id'], self.app.channel(config),
                        'pending', 'synthetic test', now(), now(), None))
        with patch('feishu_sender.send') as send:
            self.assertEqual(self.app.dispatch(), {'status': 'nothing_pending'})
            send.assert_not_called()
        restored = LiveConnections(self.app.core, self.root)
        with restored.core.db() as db:
            status, receipt = db.execute("SELECT status,receipt FROM live_outbox WHERE id='old-test'").fetchone()
        self.assertEqual((status, json.loads(receipt)['code']), ('failed', 'interrupted_test_not_sent'))

    def test_transport_exception_records_unknown_and_does_not_retry(self):
        self.enable()
        self.publish('orders', posting='SYN-UNKNOWN')
        self.confirm_current_orders()
        with patch('feishu_sender.send', side_effect=RuntimeError('synthetic interrupted send')) as send:
            self.assertEqual(self.app.dispatch()['status'], 'unknown')
            self.assertEqual(self.app.dispatch()['status'], 'nothing_pending')
            send.assert_called_once()
        with self.app.core.db() as db:
            status, receipt = db.execute("SELECT status,receipt FROM live_outbox WHERE event_key LIKE 'order:%'").fetchone()
        self.assertEqual(status, 'unknown')
        self.assertNotIn('synthetic interrupted send', receipt)

    def test_restart_keeps_the_claimed_snapshot_and_does_not_apply_a_late_reply(self):
        self.enable()
        self.publish('orders', posting='SYN-LATE-REPLY')
        self.confirm_current_orders()
        source_sha = self.app.status()['orders']['sha256']
        started = threading.Event()
        release = threading.Event()

        def transport(*_):
            started.set()
            if not release.wait(5):
                raise TimeoutError()
            return {'outcome': 'confirmed', 'code': '0'}

        with patch('feishu_sender.send', side_effect=transport) as send, ThreadPoolExecutor(1) as worker:
            pending = worker.submit(self.app.dispatch)
            try:
                self.assertTrue(started.wait(3))
                restored = LiveConnections(self.app.core, self.root)
                with restored.core.db() as db:
                    status, message, receipt = db.execute(
                        "SELECT status,message,receipt FROM live_outbox WHERE event_key LIKE 'order:%'"
                    ).fetchone()
                self.assertEqual(status, 'unknown')
                self.assertEqual(json.loads(receipt), {'code': 'interrupted_delivery_unknown',
                    'source_snapshot_sha256': source_sha, 'message_sha256': digest(message)})
                self.assertEqual(restored.dispatch()['status'], 'nothing_pending')
            finally:
                release.set()
            result = pending.result(timeout=5)
            self.assertEqual((result['status'], result['code']), ('unknown', 'delivery_claim_no_longer_current'))
            send.assert_called_once()
        with restored.core.db() as db:
            self.assertEqual(db.execute('SELECT status,receipt FROM live_outbox WHERE id=?', (result['id'],)).fetchone(),
                             ('unknown', receipt))

    def test_feishu_test_result_does_not_verify_a_different_signing_key(self):
        self.configure()
        self.app.configure({'feishu_webhook': HOOK, 'feishu_target_label': 'Synthetic group',
                            'feishu_signing_secret': 'synthetic-first-signing-key'})

        def rotate_signer(*_):
            self.app.configure({'feishu_signing_secret': 'synthetic-second-signing-key'})
            return {'outcome': 'confirmed', 'code': '0'}

        with patch('feishu_sender.send', side_effect=rotate_signer) as send:
            self.assertEqual(self.app.test_feishu()['status'], 'sent')
            send.assert_called_once()
        self.assertFalse(self.app.status()['feishu_test_verified'])

    def test_cancelled_order_is_rechecked_before_send(self):
        self.enable();self.publish('orders',posting='SYN-NEW');self.publish('orders',posting='SYN-NEW',status='cancelled')
        self.confirm_current_orders()
        with patch('feishu_sender.send')as send:
            self.assertEqual(self.app.dispatch()['code'],'order_no_longer_pending');send.assert_not_called()

    def test_stale_source_holds_pending_notification(self):
        self.enable();self.publish('orders',posting='SYN-NEW')
        self.confirm_current_orders()
        config=self.app.config();snapshot=self.app.snapshot(config['connection_id'],'orders')
        with self.app.core.db()as db:db.execute('UPDATE live_snapshots SET observed=? WHERE id=?',((datetime.now(timezone.utc)-timedelta(hours=2)).isoformat(),snapshot['id']))
        with patch('feishu_sender.send')as send:self.assertEqual(self.app.dispatch()['status'],'waiting_fresh_data');send.assert_not_called()

    def test_stock_low_episode_and_zero_escalation_are_deduplicated(self):
        self.enable();self.publish('stock',value=4);self.publish('stock',value=3)
        with self.app.core.db()as db:self.assertEqual(db.execute("SELECT count(*) FROM live_outbox WHERE event_key LIKE 'stock:%'").fetchone()[0],1)
        self.publish('stock',value=1)
        with self.app.core.db()as db:self.assertEqual(db.execute("SELECT count(*) FROM live_outbox WHERE event_key LIKE 'stock:%'").fetchone()[0],2)
        self.publish('stock',value=10);self.publish('stock',value=4)
        with self.app.core.db()as db:self.assertEqual(db.execute("SELECT count(*) FROM live_outbox WHERE event_key LIKE 'stock:%'").fetchone()[0],3)

    def test_unconfirmed_stock_basis_keeps_available_unknown(self):
        self.configure();self.publish('stock',value=1)
        self.assertIsNone(self.app.inventory_rows()[0]['available']);self.assertEqual(self.app.alerts()['alerts'],[])

    def test_new_channel_requires_new_receipt_and_does_not_retarget(self):
        self.enable();self.publish('orders',posting='SYN-NEW')
        self.app.configure({'feishu_target_label':'Other synthetic group'})
        self.assertFalse(self.app.status()['notifications_enabled']);self.assertFalse(self.app.status()['feishu_received_confirmed'])
        self.confirm_current_orders()
        with patch('feishu_sender.send', return_value={'outcome':'confirmed','code':'0'}):
            self.app.test_feishu()
        self.app.configure({'feishu_received_confirmed': True, 'notifications_enabled': True})
        with patch('feishu_sender.send')as send:
            self.assertEqual(self.app.dispatch()['code'],'channel_changed_no_retarget');send.assert_not_called()

    def test_failed_sync_retains_previous_snapshot_and_records_partial_status(self):
        self.configure();self.publish('orders');previous=self.app.snapshot(self.app.config()['connection_id'],'orders')['sha256']
        with patch('ozon_reader.fetch',side_effect=ozon_reader.ConnectionIssue('synthetic_failure')):
            ident=self.app.start_sync()['id']
            for _ in range(100):
                result=self.app.status()['last_job']
                if result['status']!='running':break
                time.sleep(.01)
        self.assertEqual(result['id'],ident);self.assertEqual(result['status'],'failed')
        self.assertEqual(self.app.snapshot(self.app.config()['connection_id'],'orders')['sha256'],previous)

    def test_failed_second_order_page_keeps_previous_review_while_stock_refreshes(self):
        self.configure()
        self.publish('orders')
        self.publish('stock')
        self.app.configure({'orders_scope_confirmed': True, 'stock_basis': 'present_minus_reserved', 'basis_confirmed': True})
        previous = self.app.status()
        order_requests = []

        def post(path, body, *_):
            if path == ozon_reader.ENDPOINTS['OGL']:
                order_requests.append(body)
                if body['cursor']:
                    raise ozon_reader.ConnectionIssue('ozon_rate_limited', 429)
                return {'postings': [raw_order('SYN-FAILED-FIRST-PAGE')], 'has_next': True, 'cursor': 'more'}, 'a' * 64
            if path == ozon_reader.ENDPOINTS['stock']:
                return {'items': [{'product_id': 10, 'stocks': []}], 'cursor': ''}, 'b' * 64
            raise ozon_reader.ConnectionIssue('ozon_auth_or_permission', 403)

        with patch('ozon_reader.post', side_effect=post):
            self.app.start_sync()
            job = self._finish()
        self.assertEqual([page['cursor'] for page in order_requests], ['', 'more'])
        self.assertEqual(order_requests[0]['filter'], order_requests[1]['filter'])
        self.assertEqual(job['status'], 'partial')
        self.assertEqual(job['result']['orders'], {'status': 'failed', 'code': 'ozon_rate_limited', 'http_status': 429})
        current = self.app.status()
        self.assertEqual(current['orders']['sha256'], previous['orders']['sha256'])
        self.assertNotEqual(current['stock']['sha256'], previous['stock']['sha256'])
        self.assertTrue(current['orders_scope_confirmed'])
        self.assertFalse(current['stock_basis_review_current'])
        self.assertEqual([row['posting_number'] for row in self.app.order_rows()], ['SYN-1'])
        self.assertEqual(self.app.inventory_rows(), [])

    def _finish(self):
        for _ in range(200):
            result=self.app.status()['last_job']
            if result['status']!='running' and not self.app.lock.locked():return result
            time.sleep(.01)
        self.fail('sync did not finish')

    def test_auth_backoff_defers_incomplete_orders_keeps_review_and_reads_other_sources(self):
        self.configure();self.app.configure({'fulfillment_modes':['OGL','FBO']});self.publish('orders')
        self.app.configure({'sync_enabled':True,'orders_scope_confirmed':True})
        before=self.app.status();calls=[]
        orders=ozon_reader.ENDPOINTS['OGL'];fbo=ozon_reader.ENDPOINTS['FBO']
        stock=ozon_reader.ENDPOINTS['stock'];sales=ozon_reader.ENDPOINTS['sales']

        def post(path, *args):
            calls.append(path)
            if path in (fbo,sales):raise ozon_reader.ConnectionIssue('ozon_auth_or_permission',403)
            raw={'postings':[raw_order('SYN-UNPUBLISHED')],'has_next':False} if path==orders else {'items':[],'cursor':''}
            return raw,'c'*64

        with patch('ozon_reader.post',side_effect=post):
            self.app.start_sync(automatic=True);first=self._finish()
            self.assertEqual(calls,[orders,fbo,stock,sales])
            self.assertEqual(first['result']['orders']['http_status'],403)
            current=self.app.status();self.assertEqual(set(current['automatic_auth_retry']),{'orders','sales'})
            self.assertEqual(current['orders'],before['orders'])
            self.assertTrue(current['orders_scope_review_current'])
            self.assertEqual(current['orders_scope_review_snapshot'],before['orders_scope_review_snapshot'])
            self.app.start_sync(automatic=True);second=self._finish()
        self.assertEqual(calls,[orders,fbo,stock,sales,stock])
        self.assertEqual(second['status'],'partial')
        self.assertEqual(second['result']['orders']['code'],'auth_retry_backoff')
        self.assertEqual(second['result']['stock']['status'],'success')
        self.assertEqual(self.app.status()['outbox'],[])

    def test_auth_backoff_persists_and_resets_only_for_read_granted_or_credentials_changed(self):
        self.configure();self.publish('orders');self.publish('stock');self.app.configure({'sync_enabled':True})
        legacy=self.app.config();legacy.pop('ozon_read_revision',None);self.app._save(legacy)
        before=self.app.status()
        denied=ozon_reader.ConnectionIssue('ozon_auth_or_permission',401)
        with patch('ozon_reader.post',side_effect=denied) as post:
            self.app.start_sync();first=self._finish();self.assertEqual(post.call_count,3)
            self.app=LiveConnections(Core(self.root/'db.sqlite'),self.root)
            self.assertEqual(self.app.start_sync(automatic=True)['status'],'deferred')
            self.assertEqual(self.app.status()['last_job']['id'],first['id'])
            self.assertEqual(post.call_count,3)
            self.assertEqual(self.app.status()['stock'],before['stock'])
            self.assertEqual(set(self.app.status()['automatic_auth_retry']),{'orders','stock','sales'})

        def recovered(path, *args):
            if path==ozon_reader.ENDPOINTS['stock']:return {'items':[],'cursor':''},'c'*64
            raise ozon_reader.ConnectionIssue('ozon_auth_or_permission',403)

        with patch('ozon_reader.post',side_effect=recovered) as post:
            self.app.start_sync();result=self._finish()
            self.assertEqual(post.call_count,3)
        self.assertEqual(result['result']['stock']['status'],'success')
        self.assertEqual(set(self.app.status()['automatic_auth_retry']),{'orders','sales'})
        self.app.configure({'store_label':'Local label','ozon_api_key':''})
        self.assertEqual(set(self.app.status()['automatic_auth_retry']),{'orders','sales'})
        with patch('live_connections.time.time',return_value=time.time()+3700):
            self.assertEqual(self.app.status()['automatic_auth_retry'],{})
        self.app.configure({'ozon_api_key':'new-synthetic-key'})
        self.assertEqual(self.app.config()['connection_id'],legacy['connection_id'])
        self.assertEqual(self.app.status()['orders'],before['orders'])
        self.assertEqual(self.app.status()['automatic_auth_retry'],{})

    def _limited(self,seconds_ago,count=1):
        with self.app.core.db() as db:
            for index in range(count):
                at=(datetime.now(timezone.utc)-timedelta(seconds=seconds_ago+index)).isoformat()
                db.execute('INSERT INTO live_http(job,endpoint,request_sha,response_sha,error,at) VALUES (?,?,?,?,?,?)',('syn',ozon_reader.ENDPOINTS['sales'],'b'*64,None,'ozon_rate_limited',at))

    def test_rate_limited_sales_backs_off_without_blocking_orders_and_stock(self):
        self.configure();self._limited(30);kinds=[]
        def fetch(config,kind,request=None):
            kinds.append(kind);return batch(kind)
        with patch('ozon_reader.fetch',side_effect=fetch):
            self.app.start_sync();result=self._finish()
        self.assertEqual(kinds,['orders','stock'])
        sales=result['result']['sales']
        self.assertEqual((sales['status'],sales['code']),('deferred','rate_limit_backoff'));self.assertGreater(sales['retry_after_seconds'],0)
        self.assertEqual(result['status'],'partial');self.assertEqual(result['result']['orders']['status'],'success')

    def test_sales_backoff_grows_expires_and_resets_after_a_successful_read(self):
        self.configure();self._limited(601)
        self.assertEqual(self.app.sales_backoff(),0)
        self._limited(601,count=3);self.assertGreater(self.app.sales_backoff(),0)
        with self.app.core.db() as db:
            db.execute('INSERT INTO live_http(job,endpoint,request_sha,response_sha,error,at) VALUES (?,?,?,?,?,?)',('syn',ozon_reader.ENDPOINTS['sales'],'b'*64,'c'*64,None,now()))
        self.assertEqual(self.app.sales_backoff(),0)

    def test_tickets_are_short_lived_and_single_use(self):
        ticket=self.app.new_setup_ticket();self.assertTrue(self.app.consume_ticket(ticket));self.assertFalse(self.app.consume_ticket(ticket))
        expired=self.app.new_setup_ticket();self.app.tickets[expired]=0;self.assertFalse(self.app.consume_ticket(expired))

    def test_workbench_does_not_fabricate_revenue_or_stock(self):
        self.configure();self.publish('orders');self.publish('stock')
        self.assertIsNone(self.app.workbench('commerce_dashboard',{})['sales'])
        self.assertIsNone(self.app.workbench('commerce_products_list',{})['products'][0]['available'])
        self.assertEqual(self.app.workbench('commerce_orders_list',{'platform':'amazon'})['orders'],[])

    def test_dashboard_exposes_raw_inventory_without_confirming_execution_basis(self):
        self.configure();self.publish('stock',value=10)
        inventory=self.app.workbench('commerce_dashboard',{})['inventory']
        self.assertEqual(inventory['groups'][0]['present'],10)
        self.assertEqual(inventory['groups'][0]['reserved'],1)
        self.assertEqual(inventory['groups'][0]['orderable_api'],9)
        self.assertEqual(inventory['sku_count'],1)
        self.assertEqual(self.app.config()['stock_basis'],'unconfirmed')
        self.assertIsNone(self.app.workbench('commerce_dashboard',{})['stock_alerts'])


class Reader(unittest.TestCase):
    def config(self):return {'fulfillment_modes':['OGL'],'lookback_days':30,'ozon_client_id':'123456','ozon_api_key':SECRET}
    def test_complete_cursor_chain_and_new_total_field(self):
        calls=[]
        def request(path,body,*credentials):
            calls.append((path,body))
            return ({'items':[{'product_id':1,'offer_id':'SYN','stocks':[]}],'cursor':'next','total_items':2} if not body['cursor'] else {'items':[{'product_id':2,'offer_id':'SYN2','stocks':[]}],'cursor':'','total_items':2}), 'b'*64
        result=ozon_reader.fetch(self.config(),'stock',request=request)
        self.assertEqual(len(result['records']),2);self.assertEqual(calls[1][1]['cursor'],'next')

    def test_top_level_ogl_order_projection_removes_buyer_identity(self):
        def request(path,body,*credentials):
            self.assertEqual(path,'/v4/posting/fbs/list')
            record=raw_order()
            record['delivery_method'].update(name='Synthetic merchant route',tpl_provider='Synthetic carrier')
            return {'postings':[record],'has_next':False,'cursor':''},'b'*64
        result=ozon_reader.fetch(self.config(),'orders',request=request)
        self.assertNotIn('SYNTHETIC-CANARY',json.dumps(result));self.assertEqual(result['records'][0]['fulfillment'],'OGL')
        self.assertEqual(result['records'][0]['delivery_provider'],'Synthetic carrier')
        self.assertEqual(result['records'][0]['delivery_method_name'],'Synthetic merchant route')

    def test_incomplete_or_changed_schema_is_not_empty_success(self):
        for payload in ({'result':{'postings':[]},'has_next':False},{'postings':[]},{'postings':[],'has_next':True,'cursor':''}):
            with self.assertRaises(ozon_reader.ConnectionIssue):ozon_reader.fetch(self.config(),'orders',request=lambda *args:(payload,'c'*64))

    def test_write_endpoints_and_unknown_quantities_are_rejected(self):
        with self.assertRaises(ozon_reader.ConnectionIssue):ozon_reader.post('/v2/products/stocks',{},'synthetic',SECRET)
        with self.assertRaises(ozon_reader.ConnectionIssue):ozon_reader.stock_projection({'product_id':1,'stocks':[{'type':'fbs','present':None,'reserved':0}]})


class Feishu(unittest.TestCase):
    def test_exact_signature_and_allowlisted_target(self):
        import base64,hmac
        expected=base64.b64encode(hmac.new(b'123\nsynthetic',b'',hashlib.sha256).digest()).decode()
        self.assertEqual(feishu_sender.signed_message('Synthetic','synthetic',123)['sign'],expected)
        for value in ('https://foreign.example/hook/123','http://open.feishu.cn/open-apis/bot/v2/hook/00000000000000000000',HOOK+'?x=1'):
            with self.assertRaises(ValueError):feishu_sender.validate_webhook(value)

    def test_business_code_precedes_legacy_code_and_timeout_is_unknown(self):
        for response,wanted in [({'code':0},'confirmed'),({'code':19024,'StatusCode':0},'rejected'),({'code':False},'uncertain'),({},'uncertain')]:
            stream=io.BytesIO(json.dumps(response).encode())
            with patch('urllib.request.build_opener')as opener:
                opener.return_value.open.return_value.__enter__.return_value=stream
                self.assertEqual(feishu_sender.send(HOOK,'','Synthetic')['outcome'],wanted)
        with patch('urllib.request.build_opener')as opener:
            opener.return_value.open.side_effect=TimeoutError()
            self.assertEqual(feishu_sender.send(HOOK,'','Synthetic')['outcome'],'uncertain')


if __name__=='__main__':unittest.main()
