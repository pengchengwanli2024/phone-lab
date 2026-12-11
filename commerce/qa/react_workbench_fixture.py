"""Explicitly synthetic local acceptance, with no model or marketplace network."""
import json
import hashlib
import os
from pathlib import Path
import sys
import time

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
if not os.environ.get('COMMERCE_STATE') or not os.environ.get('COMMERCE_PORT'):
    raise SystemExit('An isolated state directory and port are required')
import server
from fixture_product_workspace import seed
from agent_runtime import model
import channel_connections


def synthetic_channel_probe():
    return {'profile_available': True, 'shared_core_configured': True, 'platforms': {
        name: {'adapter_available': True, 'credentials_present': False,
               'missing_fields': ['SYNTHETIC_APP_CREDENTIAL'], 'gateway_enabled': False,
               'runtime_status': 'not_running'}
        for name in ('feishu', 'wecom', 'wecom_callback', 'weixin', 'dingtalk')}}


channel_connections.probe_profile = synthetic_channel_probe


def fake_model(payload, cancelled):
    if cancelled():
        raise model.Cancelled()
    if not payload['observations']:
        decision = {'phase': 'inspect', 'calls': [payload['tools'][0]]}
    else:
        questions = ['合成验收：请补充目标时间范围。'] if os.environ.get('COMMERCE_QA_LAYOUT_QUESTIONS') == '1' else []
        decision = {'phase': 'answer', 'answer': '合成验收：已读取当前允许的商品资料；成本仍由确定性计算器核对。', 'questions': questions, 'evidence_refs': ['R1'], 'proposals': []}
    return {'decision': decision, 'provider': 'synthetic-no-network', 'model': 'synthetic'}


model.invoke = fake_model
app = server.Commerce(server.STATE)
if os.environ.get('COMMERCE_QA_OPERATING_CONTROL') == '1':
    from fixture_operating_control import seed as seed_operating_control
    seed_operating_control(app)
    import webbrowser
    def capture_local_open(url, *args, **kwargs):
        (server.STATE/'qa-open-url.json').write_text(json.dumps({'url':url}))
        return True
    webbrowser.open = capture_local_open
original_invoke = app.invoke
loop_fault = {'remaining': 0}
loop_evidence = {'revision': 0}
experiment_original_scope = None
original_loop_create = app.agent_runtime.create
original_pipeline_get = app.operating_pipeline.get


def loop_create_with_explicit_fault(*args, **kwargs):
    if loop_fault['remaining'] > 0:
        loop_fault['remaining'] -= 1
        raise ValueError('agent_case_unavailable')
    return original_loop_create(*args, **kwargs)


if os.environ.get('COMMERCE_QA_OPERATING_LOOP') == '1':
    app.agent_runtime.create = loop_create_with_explicit_fault
    def pipeline_get_with_explicit_evidence(*args, **kwargs):
        value = original_pipeline_get(*args, **kwargs)
        if loop_evidence['revision']:
            for stage in value.get('stages', []):
                if stage.get('id') == 'research':
                    stage['missing'] = [*stage.get('missing', []), 'Synthetic evidence revision ' + str(loop_evidence['revision'])]
        return value
    app.operating_pipeline.get = pipeline_get_with_explicit_evidence


def invoke_with_explicit_fault(tool, args=None, client='local'):
    global experiment_original_scope
    if tool == 'commerce_qa_experiment_subject' and client == 'test':
        mode = (args or {}).get('mode')
        with app.core.atomic() as db:
            raw, = db.execute('SELECT scope FROM org_cases WHERE id=?', (case_id,)).fetchone()
            scope = json.loads(raw)
            if scope.get('synthetic') is not True or mode not in ('change', 'restore'):
                raise ValueError('qa_synthetic_experiment_case_required')
            if mode == 'change':
                experiment_original_scope = raw
                raw = json.dumps({**scope, 'sku': 'SYN-EXPERIMENT-CHANGED-SKU'})
            elif experiment_original_scope is not None:
                raw = experiment_original_scope
            db.execute('UPDATE org_cases SET scope=? WHERE id=?', (raw, case_id))
        return {'changed': mode == 'change'}
    if os.environ.get('COMMERCE_QA_ACCEPTANCE_INDEX') == '1' and tool == 'commerce_qa_change_acceptance_stock':
        from test_live_connections import batch
        config = app.live.config()
        drifted = batch('stock', value=21)
        drifted['records'][0]['stocks'].append({'type': 'fbo', 'present': 5, 'reserved': 0, 'sku': '124'})
        app.live._publish(config['connection_id'], 'stock', drifted, config, False)
        return {'snapshot_changed': True}
    if os.environ.get('COMMERCE_QA_OPERATING_LOOP') == '1' and tool == 'commerce_qa_loop_failure':
        count = args.get('count', 1)
        if type(count) is not int or not 0 <= count <= 3:
            raise ValueError('invalid_qa_loop_failure')
        loop_fault['remaining'] = count
        return {'remaining': count}
    if os.environ.get('COMMERCE_QA_OPERATING_LOOP') == '1' and tool == 'commerce_qa_loop_evidence_change':
        currency = args.get('currency')
        if currency not in ('CNY', 'RUB', 'USD'):
            raise ValueError('invalid_qa_loop_currency')
        app.organization.set_currency(args['case_id'], currency)
        loop_evidence['revision'] += 1
        return {'case_id': args['case_id'], 'currency': currency, 'evidence_revision': loop_evidence['revision']}
    result = original_invoke(tool, args or {}, client)
    # QA-only opt-in: commit the real synthetic action, then withhold its response
    # past the browser timeout. This checks unknown recovery without faking data.
    fault = server.STATE / '.delay-next-cost-response'
    if tool == 'commerce_a2ui_action' and fault.is_file():
        fault.unlink()
        time.sleep(22)
    return result


app.invoke = invoke_with_explicit_fault
if os.environ.get('COMMERCE_QA_LISTING_SCHEMA')=='1':
    from fixture_listing_schema import seed as seed_listing_schema
    seed_listing_schema(app)
marker = server.STATE / 'fixture.json'
case_id = json.loads(marker.read_text())['case_id'] if marker.exists() else seed(app)
if os.environ.get('COMMERCE_QA_ACCEPTANCE_INDEX') == '1':
    current = app.live.status()
    app.live.configure({
        'orders_scope_confirmed': True, 'stock_basis': 'present_minus_reserved',
        'basis_confirmed': True, 'expected_orders_sha256': current['orders']['sha256'],
        'expected_stock_sha256': current['stock']['sha256'],
    })
identity_case_id = None
settlement_scope = None
delivery_fixture = None
decision_fixture = None
if os.environ.get('COMMERCE_QA_PRODUCT_IDENTITY') == '1':
    from fixture_product_identity import install as install_product_identity
    identity_case_id, target_case_id = install_product_identity(app, case_id)
if os.environ.get('COMMERCE_QA_SETTLEMENT') == '1':
    from fixture_settlement import install as install_settlement
    settlement_scope = install_settlement(app)
if os.environ.get('COMMERCE_QA_MESSAGE_DELIVERY') == '1':
    from fixture_message_delivery import install as install_message_delivery
    delivery_fixture = install_message_delivery(app)
if os.environ.get('COMMERCE_QA_PRODUCT_DECISION') == '1':
    from fixture_product_decision import install as install_product_decision
    decision_fixture = install_product_decision(app, case_id)
if os.environ.get('COMMERCE_QA_LISTING_RELEASE')=='1':
    from fixture_listing_release import install as install_listing_release
    install_listing_release(app,case_id)
marker.write_text(json.dumps({'case_id': case_id, 'target_case_id': case_id,
                              **({'settlement_scope': settlement_scope} if settlement_scope else {}),
                              **({'delivery_fixture': delivery_fixture} if delivery_fixture else {}),
                              **({'decision_fixture': decision_fixture} if decision_fixture else {}),
                              **({'candidate_id': identity_case_id} if identity_case_id else {})}))
if os.environ.get('COMMERCE_QA_OPERATING_LOOP')=='1':
    from fixture_operating_loop import install as install_operating_loop
    install_operating_loop(app, case_id)
if os.environ.get('COMMERCE_QA_PAGE_CONTEXT')=='1':
    from fixture_page_context import seed as seed_page_context
    seed_page_context(app)
if os.environ.get('COMMERCE_QA_OWNER_REVIEW')=='1':
    from fixture_owner_review import install as install_owner_review
    install_owner_review(app)
if os.environ.get('COMMERCE_QA_SUBMISSION')=='1':
    from fixture_listing_submission import install as install_submission
    install_submission(app,first_trial=os.environ.get('COMMERCE_QA_FIRST_TRIAL_LAUNCH')=='1')
if os.environ.get('COMMERCE_QA_LISTING_ACTIONS')=='1':
    from fixture_listing_actions import install as install_listing_actions
    install_listing_actions(app)
if os.environ.get('COMMERCE_QA_MODEL_EVALUATIONS')=='1':
    from fixture_model_evaluations import seed as seed_model_evaluations
    seed_model_evaluations(app)
if os.environ.get('COMMERCE_QA_INTEL') == '1':
    # This UI fixture uses persisted synthetic evidence. Automatic quote refresh
    # must not turn a browser regression into a real upstream network run.
    import intel_live
    def no_live_network(*args, **kwargs):
        raise ValueError('upstream_connection_or_format_error')
    intel_live.fetch_json = no_live_network
    from seed_intel_workspace import seed as seed_intelligence
    seed_intelligence(server.STATE)
    from crawler_feed_bridge import SOURCES
    sample = app.intelligence.search(source='wto')['items'][0]
    for source in ('hmrc', 'transport'):
        row = {**sample, 'id': hashlib.sha256(('synthetic-' + source).encode()).hexdigest()[:24], 'source': source,
               'category': SOURCES[source]['category'], 'title': 'Synthetic ' + source + ' bulletin',
               'url': 'https://example.org/' + source}
        with app.core.db() as db:
            app.intelligence.store.archive(db, row, time.time())
            db.execute('INSERT INTO intel_items VALUES (?,?,?)', (row['id'], source, json.dumps(row)))
# Deliberately public test-only credential; this fixture never contains real data.
if os.environ.get('COMMERCE_QA_ARTICLE_BATCHES')=='1':
    from article_binding import text_hash
    row=dict(id='f'*24,source='fed',source_key='synthetic-body-batch',title='Synthetic batch bulletin',
        url='https://www.federalreserve.gov/newsevents/pressreleases/synthetic-batch.htm',published=1700001300,
        category='macro',country=None,country_code=None,location=None,publisher_alert=None,collected_at='2026-01-01T00:00:00Z')
    with app.core.db()as db:
        app.intelligence.store.archive(db,row,time.time());db.execute('INSERT OR REPLACE INTO intel_items VALUES (?,?,?)',(row['id'],row['source'],json.dumps(row)))
    def synthetic_article(doc):
        text='Synthetic batch customs evidence. 25 USD. '*8
        return dict(text=text,content_sha256=text_hash(text),source_url=doc['url'],captured_at='2026-01-01T00:00:00Z',routes=['synthetic-a','synthetic-b'])
    app.articles.fetcher=synthetic_article
server.Handler.secret = 'synthetic-workbench-preview'
(server.STATE / 'auth.token').write_text(server.Handler.secret)
server.Handler.service = app
original_get = server.Handler.do_GET


def get(handler):
    if handler.path == '/harness-open':
        descriptor = server.STATE / 'native-host.json'
        if not descriptor.is_file():
            return handler.answer(503, {'error': 'isolated_host_not_ready'})
        return handler.answer(303, '', headers={'Location': json.loads(descriptor.read_text())['url']})
    return original_get(handler)


server.Handler.do_GET = get
app.agent_runtime.start()
if os.environ.get('QA_SUBMISSION_ONLY') != '1':
    qa_tick = os.environ.get('COMMERCE_QA_AUTONOMY_INTERVAL')
    app.autonomy.start(tick_seconds=float(qa_tick)) if qa_tick else app.autonomy.start()
(server.STATE / 'qa-server.pid').write_text(str(os.getpid()))
print('Synthetic React acceptance server ready on loopback', flush=True)
try:
    server.CommerceHTTPServer(('127.0.0.1', server.PORT), server.Handler).serve_forever()
finally:
    app.listing_submissions.stop()
    app.listing_releases.stop()
    app.listing_schema.stop()
    if os.environ.get('QA_SUBMISSION_ONLY') != '1':
        app.autonomy.stop()
    app.agent_runtime.stop()
