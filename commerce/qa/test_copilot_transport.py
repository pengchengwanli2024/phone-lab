"""Isolated real HTTP/stdio acceptance; synthetic provider, no installed-host claim."""
import base64
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class CopilotTransport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='commerce-transport-')
        cls.state = Path(cls.temp.name) / 'state'
        cls.state.mkdir(mode=0o700)
        cls.secret = 'synthetic-transport-acceptance-only'
        (cls.state / 'auth.token').write_text(cls.secret)
        (cls.state / 'auth.token').chmod(0o600)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            cls.port = listener.getsockname()[1]
        cls.origin = f'http://127.0.0.1:{cls.port}'
        cls.env = {**os.environ, 'COMMERCE_STATE': str(cls.state), 'COMMERCE_PORT': str(cls.port)}
        cls.process = None
        try:
            cls.start_server()
        except Exception:
            cls.stop_server()
            cls.temp.cleanup()
            raise

    @classmethod
    def start_server(cls):
        cls.process = subprocess.Popen([sys.executable, str(ROOT / 'qa/fixture_copilot.py')],
            env=cls.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if cls.process.poll() is not None:
                raise AssertionError('isolated synthetic service exited')
            try:
                cls.http('/v1/health')
                return
            except (OSError, ValueError):
                time.sleep(.05)
        raise AssertionError('isolated synthetic service startup deadline')

    @classmethod
    def stop_server(cls):
        if cls.process is not None and cls.process.poll() is None:
            cls.process.terminate()
            try:
                cls.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.process.kill()
                cls.process.wait(timeout=5)

    @classmethod
    def tearDownClass(cls):
        cls.stop_server()
        cls.temp.cleanup()

    @classmethod
    def http(cls, path, data=None, auth=True, headers=None):
        body = None if data is None else json.dumps(data).encode()
        request_headers = {'Content-Type': 'application/json'}
        if auth:
            request_headers['Authorization'] = 'Bearer ' + cls.secret
        request_headers.update(headers or {})
        request = urllib.request.Request(cls.origin + path, data=body, headers=request_headers)
        with urllib.request.urlopen(request, timeout=8) as response:
            return json.load(response)

    @classmethod
    def call(cls, name, arguments=None):
        return cls.http('/v1/invoke', {'tool': name, 'arguments': arguments or {}, 'client': 'test'})

    def poll_run(self, thread_id, run_id, expected):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            thread = self.call('commerce_copilot_get', {'thread_id': thread_id})
            run = next((t['run'] for t in thread['turns'] if t['run']['id'] == run_id), None)
            if run and run['status'] in expected:
                return run
            if run:
                self.assertNotIn(run['status'], {'failed'} - set(expected))
            time.sleep(.05)
        self.fail('synthetic run completion deadline')

    def test_01_auth_and_host_origin_rejection(self):
        invoke = {'tool': 'commerce_status', 'arguments': {}, 'client': 'test'}
        for path, data in [('/v1/health', None), ('/v1/invoke', invoke)]:
            for auth, headers, code in [(False, {}, 401), (True, {'Origin': 'https://hostile.example'}, 403),
                                        (True, {'Host': 'hostile.example'}, 403)]:
                with self.subTest(route=path, status=code):
                    with self.assertRaises(urllib.error.HTTPError) as raised:
                        self.http(path, data, auth=auth, headers=headers)
                    self.assertEqual(raised.exception.code, code)
                    raised.exception.close()
        self.assertEqual(self.http('/v1/health')['status'], 'ready')

    def test_02_http_idempotent_context_followup_and_presentation(self):
        # Optional knowledge failure does not block discovery, send or runner reads.
        with self.assertRaises(urllib.error.HTTPError) as raised:
            self.call('commerce_knowledge_list')
        self.assertEqual(raised.exception.code, 400)
        raised.exception.close()
        self.assertEqual(self.call('commerce_status')['version'], '0.1.0')
        opened = self.call('commerce_copilot_open', {'context': {'module': 'overview', 'demo': True}, 'idempotency_key': 'http-thread'})
        first = self.call('commerce_copilot_send', {'thread_id': opened['id'], 'context_sha256': opened['context_sha256'], 'message': 'Inspect current runtime', 'idempotency_key': 'http-first'})
        run_id = first['latest_run']['id']
        replay = self.call('commerce_copilot_send', {'thread_id': opened['id'], 'context_sha256': opened['context_sha256'], 'message': 'Inspect current runtime', 'idempotency_key': 'http-first'})
        self.assertEqual(replay['latest_run']['id'], run_id)
        completed = self.poll_run(opened['id'], run_id, {'completed'})
        self.assertEqual(completed['presentation']['schema'], 'commerce-generative-surface-v1')
        followup = self.call('commerce_copilot_send', {'thread_id': opened['id'], 'context_sha256': opened['context_sha256'], 'message': 'Explain the previous evidence', 'idempotency_key': 'http-followup'})
        followup_id = followup['latest_run']['id']
        self.assertNotEqual(followup_id, run_id)
        self.poll_run(opened['id'], followup_id, {'completed'})
        thread = self.call('commerce_copilot_get', {'thread_id': opened['id']})
        self.assertEqual(len(thread['turns']), 2)
        self.assertEqual({t['run']['id'] for t in thread['turns']}, {run_id, followup_id})
        changed = self.call('commerce_copilot_context', {'thread_id': thread['id'],
            'expected_context_sha256': thread['context_sha256'], 'context': {'module': 'products', 'demo': True}})
        self.assertNotEqual(changed['context_sha256'], thread['context_sha256'])
        self.assertEqual(self.call('commerce_copilot_get', {'thread_id': thread['id']})['total_turns'], 2)

    def test_03_cancel_running_and_reconstruct_server(self):
        opened = self.call('commerce_copilot_open', {'context': {'module': 'overview', 'demo': True}, 'idempotency_key': 'http-cancel-thread'})
        sent = self.call('commerce_copilot_send', {'thread_id': opened['id'], 'context_sha256': opened['context_sha256'], 'message': 'slow synthetic cancellable request', 'idempotency_key': 'http-slow'})
        run_id = sent['latest_run']['id']
        self.poll_run(opened['id'], run_id, {'running'})
        self.call('commerce_copilot_cancel', {'thread_id': opened['id'], 'run_id': run_id})
        self.poll_run(opened['id'], run_id, {'cancelled'})
        self.stop_server()
        self.start_server()
        restored = self.call('commerce_copilot_get', {'thread_id': opened['id']})
        self.assertEqual(restored['latest_run']['status'], 'cancelled')
        self.assertEqual(len(restored['turns']), 1)
        replay = self.call('commerce_copilot_send', {'thread_id': opened['id'], 'context_sha256': opened['context_sha256'], 'message': 'slow synthetic cancellable request', 'idempotency_key': 'http-slow'})
        self.assertEqual(replay['latest_run']['id'], run_id)

    def rpc(self, process, method, params=None):
        request = {'jsonrpc': '2.0', 'id': 'acceptance', 'method': method, 'params': params or {}}
        process.stdin.write(json.dumps(request) + '\n')
        process.stdin.flush()
        ready, _, _ = select.select([process.stdout], [], [], 15)
        self.assertTrue(ready, 'stdio MCP response deadline')
        response = json.loads(process.stdout.readline())
        self.assertNotIn('error', response)
        return response['result']

    def mcp_call(self, process, name, arguments=None):
        result = self.rpc(process, 'tools/call', {'name': name, 'arguments': arguments or {}})
        self.assertFalse(result.get('isError'), 'synthetic MCP tool failed')
        return result['structuredContent']

    def test_05_http_followups_edit_withdraw_and_unknown_pause_resume(self):
        thread = self.call('commerce_copilot_open', {'context':{'module':'orders','demo':True}, 'idempotency_key':'http-queue'})
        sent = self.call('commerce_copilot_send', {'thread_id':thread['id'], 'context_sha256':thread['context_sha256'], 'message':'slow synthetic response', 'idempotency_key':'slow-queue'})
        binding = {'thread_id':thread['id'], 'context_sha256':thread['context_sha256'], 'after_run_id':sent['latest_run']['id']}
        queue = self.call('commerce_copilot_followup_add', {**binding, 'message':'原队列消息', 'idempotency_key':'queued'})
        item = queue['items'][0]
        queue = self.call('commerce_copilot_followup_change', {'thread_id':thread['id'], 'item_id':item['id'], 'expected_revision':queue['revision'], 'operation':'edit', 'message':'已修改队列消息'})
        self.assertEqual(queue['items'][0]['message'], '已修改队列消息')
        queue = self.call('commerce_copilot_followup_change', {'thread_id':thread['id'], 'item_id':item['id'], 'expected_revision':queue['revision'], 'operation':'cancel'})
        self.assertEqual(queue['items'][0]['status'], 'cancelled')
        self.call('commerce_copilot_cancel', {'thread_id':thread['id'],'run_id':sent['latest_run']['id']})
        self.poll_run(thread['id'], sent['latest_run']['id'], {'cancelled'})
        unknown = self.call('commerce_copilot_send', {'thread_id':thread['id'], 'context_sha256':thread['context_sha256'], 'message':'unknown synthetic response', 'idempotency_key':'unknown-queue'})
        queue = self.call('commerce_copilot_followup_add', {**binding, 'after_run_id':unknown['latest_run']['id'], 'message':'Inspect scoped evidence after uncertainty', 'idempotency_key':'after-unknown'})
        outcome = self.poll_run(thread['id'], unknown['latest_run']['id'], {'unknown'})
        self.assertEqual(outcome['status'], 'unknown')
        queue = self.call('commerce_copilot_followup_list', {'thread_id':thread['id']})
        self.assertTrue(queue['paused'])
        self.assertEqual(self.call('commerce_copilot_get', {'thread_id':thread['id']})['total_turns'], 2)
        self.call('commerce_copilot_followup_resume', {'thread_id':thread['id'], 'expected_revision':queue['revision'], 'context_sha256':thread['context_sha256']})
        deadline = time.monotonic()+12
        while time.monotonic()<deadline:
            current = self.call('commerce_copilot_get', {'thread_id':thread['id']})
            if current['total_turns']==3 and current['latest_run']['status']=='completed':break
            time.sleep(.05)
        self.assertEqual(current['total_turns'],3)
        self.assertEqual(current['latest_run']['status'],'completed')
        self.assertEqual(current['turns'][1]['run']['id'],unknown['latest_run']['id'])

    def test_04_three_stdio_clients_share_threads_runs_and_annotations(self):
        clients = []
        names = ['codex', 'hermes', 'harness']
        expected = {'commerce_copilot_' + suffix for suffix in ['open', 'list', 'get', 'send', 'context', 'cancel', 'apply', 'model', 'catalog', 'events', 'capabilities', 'capability_check', 'activity']}
        expected |= {'commerce_copilot_followup_' + suffix for suffix in ['list','add','change','resume']}
        expected |= {'commerce_copilot_material_' + suffix for suffix in ['capabilities','preflight','upload','upload_begin','upload_chunk','upload_finish','upload_cancel','reference','list','get','preview','remove']}
        try:
            for name in names:
                process = subprocess.Popen([sys.executable, str(ROOT / 'mcp_server.py'), name], env=self.env,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
                clients.append(process)
                hello = self.rpc(process, 'initialize', {'protocolVersion': '2025-11-25',
                    'clientInfo': {'name': 'synthetic-' + name, 'version': '1'}, 'capabilities': {}})
                self.assertEqual(hello['protocolVersion'], '2025-11-25')
                self.assertEqual(hello['serverInfo']['name'], 'commerce-backend')
                tools = {t['name']: t for t in self.rpc(process, 'tools/list')['tools'] if t['name'].startswith('commerce_copilot_')}
                self.assertEqual(set(tools), expected)
                model_schema = tools['commerce_copilot_model']['inputSchema']
                self.assertEqual(set(model_schema['required']), {'thread_id', 'model_id', 'expected_revision'})
                self.assertEqual(set(model_schema['properties']), {'thread_id', 'model_id', 'expected_revision'})
                self.assertFalse(model_schema['additionalProperties'])
                for tool_name, tool in tools.items():
                    annotation = tool['annotations']
                    self.assertEqual(annotation['readOnlyHint'], tool_name in {'commerce_copilot_capabilities','commerce_copilot_capability_check','commerce_copilot_activity','commerce_copilot_catalog','commerce_copilot_events','commerce_copilot_list','commerce_copilot_get','commerce_copilot_followup_list','commerce_copilot_material_capabilities','commerce_copilot_material_preflight','commerce_copilot_material_list','commerce_copilot_material_get','commerce_copilot_material_preview'})
                    self.assertEqual(annotation['openWorldHint'], tool_name in {'commerce_copilot_send','commerce_copilot_followup_add','commerce_copilot_followup_change','commerce_copilot_followup_resume'})
                    self.assertFalse(annotation['destructiveHint'])
            thread = self.mcp_call(clients[0], 'commerce_copilot_open', {'context': {'module': 'orders', 'demo': True}, 'idempotency_key': 'three-clients'})
            self.assertEqual(thread['turns'], [])
            run_ids = []
            for index, process in enumerate(clients):
                current = self.mcp_call(process, 'commerce_copilot_get', {'thread_id': thread['id']})
                self.assertEqual(current['id'], thread['id'])
                self.assertEqual(len(current['turns']), index)
                sent = self.mcp_call(process, 'commerce_copilot_send', {'thread_id': thread['id'],
                    'context_sha256': current['context_sha256'], 'message': 'Inspect scoped evidence turn ' + str(index),
                    'idempotency_key': 'client-turn-' + str(index)})
                ident = sent['latest_run']['id']
                run_ids.append(ident)
                self.poll_run(thread['id'], ident, {'completed'})
            for process in clients:
                shared = self.mcp_call(process, 'commerce_copilot_get', {'thread_id': thread['id']})
                self.assertEqual([t['run']['id'] for t in shared['turns']], run_ids)
                self.assertTrue(all(t['run']['result']['provider'] == 'synthetic-no-network' for t in shared['turns']))
            # These are real stdio calls from separate clients, sharing one local receipt.
            material = self.mcp_call(clients[0], 'commerce_copilot_material_upload', {
                'thread_id':thread['id'], 'context_sha256':thread['context_sha256'],
                'filename':'synthetic.txt', 'mime_type':'text/plain',
                'content_base64':base64.b64encode(b'Synthetic selected reference').decode(), 'idempotency_key':'mcp-material'})
            listed = self.mcp_call(clients[1], 'commerce_copilot_material_list', {'thread_id':thread['id']})
            self.assertEqual(listed['items'][0]['id'], material['id'])
            detail = self.mcp_call(clients[2], 'commerce_copilot_material_get', {'thread_id':thread['id'], 'material_id':material['id']})
            self.assertEqual(detail['text'], 'Synthetic selected reference')
            self.assertNotIn('content_base64', detail)
            queue = self.mcp_call(clients[2], 'commerce_copilot_followup_list', {'thread_id':thread['id']})
            self.assertEqual(queue['items'], [])
            self.assertTrue(set(names) <= set(self.call('commerce_status')['clients']))
        finally:
            for process in clients:
                process.stdin.close()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                process.stdout.close()

    def test_05_report_scope_is_preserved_over_http(self):
        report = self.call('commerce_report_create', {'demo': True, 'platform': 'amazon', 'market': 'US',
            'store_id': 'amazon-demo', 'idempotency_key': 'transport-scoped-report'})
        self.assertEqual(report['scope']['platform'], 'amazon')
        self.assertEqual(report['scope']['store_id'], 'amazon-demo')
        self.assertEqual(report['scope']['market'], 'US')
        self.assertIn('28,640', report['content'])
        self.assertNotIn('128,640', report['content'])


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CopilotTransport)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    # Persist only synthetic outcomes; no tokens, state paths, run IDs or logs.
    destination = ROOT.parent / '.commerce-state/verification/assistant-upgrade-20261112/copilot-transport-result.json'
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.write_text(json.dumps({'status': 'passed' if result.wasSuccessful() else 'failed',
        'tests_run': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors),
        'provider': 'synthetic-no-network', 'transports': ['HTTP', 'stdio MCP'],
        'stdio_client_labels': ['codex', 'hermes', 'harness'],
        'installed_host_compatibility_verified': False, 'external_writes': False,
        'checks': ['authenticated HTTP invoke', 'host/origin rejection', 'idempotent message identity',
            'completed synthetic presentation', 'context followup and frozen-context replay', 'running cancellation',
            'server reconstruction persistence', 'three stdio clients share thread/run state',
            'copilot tool annotations', 'optional knowledge failure isolation', 'report scope filters']},
        ensure_ascii=False, indent=2) + '\n')
    sys.exit(0 if result.wasSuccessful() else 1)
