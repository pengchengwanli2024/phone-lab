"""Real SQLite runtime behavior; no live model, cloud, or business writes."""
from pathlib import Path
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from commerce_core import Core

class Service:
    def __init__(self,path):
        self.state=Path(path);self.core=Core(self.state/'test.sqlite');self.calls=[]
    def invoke(self,name,args,client='local'):
        self.calls.append((name,args))
        if name=='commerce_runtime_status':return {'mode':'unconfigured','source':'local'}
        if name=='commerce_unit_economics':return {'total':args['input']['price']*2}
        if name=='commerce_organization_board':return {'case_id':args['case_id'],'observed':True}
        raise ValueError('unexpected_test_tool')

class RuntimeCase(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('extension_runtime').loader,'extension runtime missing')
        from extension_runtime import ExtensionRuntime
        self.temp=tempfile.TemporaryDirectory();self.service=Service(self.temp.name);self.app=ExtensionRuntime(self.service)
    def tearDown(self):self.app.stop();self.temp.cleanup()
    def call(self,op,**args):return self.app.invoke('commerce_extension_'+op,args)
    def save(self,name='Read',**extra):
        value={'kind':'skill','name':name,'spec':{'steps':[{'id':'read','uses':{'builtin':'commerce_runtime_status'}}],'output':{'$ref':'steps.read'}},**extra}
        return self.call('save',definition=value)
    def preview_package(self,document,provenance=None):
        raw=document if isinstance(document,str) else json.dumps(document)
        provenance=provenance or {'source':'user_json','label':'Synthetic fixture'}
        return raw,provenance,self.call('package_preview',document=raw,provenance=provenance)
    def import_package(self,document,provenance=None):
        raw,provenance,preview=self.preview_package(document,provenance)
        return self.call('import',document=raw,provenance=provenance,expected_package_sha256=preview['package_sha256'])
    def drain(self,run):
        end=time.monotonic()+3
        while time.monotonic()<end:
            self.app.tick();value=self.call('run_get',run_id=run['id'])
            if value['status'] not in ('queued','running'):return value
            time.sleep(.01)
        self.fail('runtime did not settle')
    def ready(self,**extra):
        test_input=extra.pop('test_input',{});ext=self.save(**extra);test=self.call('test',extension_id=ext['id'],input=test_input,idempotency_key='test-'+ext['id']);self.assertEqual(self.drain(test)['status'],'succeeded')
        return self.call('enable',extension_id=ext['id'],expected_version=ext['version'],enabled=True)
class Runtime(RuntimeCase):
    def test_success_and_enable_readiness_are_published_atomically(self):
        ext=self.save();run=self.call('test',extension_id=ext['id'],idempotency_key='atomic-test');observed=[]
        original=self.app._store
        def observe(db,value):
            if value['test'] and value['status']=='succeeded':observed.append(self.app._entry(db,ext['id'])['test_status'])
            return original(db,value)
        with patch.object(self.app,'_store',side_effect=observe):self.app._process(run['id'])
        self.assertEqual(observed,['passed'])
        self.assertTrue(self.call('enable',extension_id=ext['id'],expected_version=ext['version'],enabled=True)['enabled'])

    def test_an_unexpected_failure_keeps_a_content_free_cause_and_still_hides_the_message(self):
        ext=self.ready();secret='SECRET_SENTINEL ' + '/' + 'Users/someone/private token=abc'
        failures=[KeyError(secret),TypeError(secret),OSError(secret),ValueError(secret)]
        for index,error in enumerate(failures):
            with self.subTest(error=type(error).__name__):
                original=self.service.invoke
                def broken(name,args,client='local',_e=error):
                    if name=='commerce_runtime_status':raise _e
                    return original(name,args,client)
                with patch.object(self.service,'invoke',side_effect=broken):
                    result=self.drain(self.call('run',extension_id=ext['id'],idempotency_key='cause-'+str(index)))
                self.assertEqual((result['status'],result['error']),('failed','extension_execution_failed'))
                self.assertEqual(result['error_cause'],{'type':type(error).__name__,'step':'root.read'})
                with self.service.core.db() as db:stored=db.execute('SELECT document FROM extension_runs WHERE id=?',(result['id'],)).fetchone()[0]
                self.assertNotIn('SECRET_SENTINEL',stored+json.dumps(result));self.assertNotIn('/' + 'Users/',stored)

    def test_a_coded_failure_carries_no_extra_cause(self):
        ext=self.ready()
        with patch.object(self.service,'invoke',side_effect=ValueError('extension_scope_mismatch')):
            result=self.drain(self.call('run',extension_id=ext['id'],idempotency_key='coded'))
        self.assertEqual(result['error'],'extension_scope_mismatch');self.assertNotIn('error_cause',result)

    def test_versioned_test_enable_run_and_core_task_identity(self):
        ext=self.ready();run=self.call('run',extension_id=ext['id'],idempotency_key='one');self.assertEqual(run['status'],'queued')
        result=self.drain(run);self.assertEqual(result['status'],'succeeded');self.assertEqual(result['output']['mode'],'unconfigured')
        self.assertEqual(self.service.core.invoke('commerce_task_get',{'task_id':result['task_id']})['status'],'completed')
        same=self.call('run',extension_id=ext['id'],idempotency_key='one');self.assertEqual(same['id'],run['id'])
        with self.assertRaisesRegex(ValueError,'idempotency_conflict'):self.call('run',extension_id=ext['id'],input={'changed':True},idempotency_key='one')
    def test_edit_preserves_versions_and_invalidates_enable_and_test(self):
        ext=self.ready();new=self.call('save',definition={**ext['definition'],'name':'Changed'},expected_version=ext['version'])
        self.assertEqual(new['version'],2);self.assertFalse(new['enabled']);self.assertEqual(self.call('get',extension_id=ext['id'],version=1)['definition']['name'],'Read')
        with self.assertRaisesRegex(ValueError,'not_tested'):self.call('enable',extension_id=ext['id'],expected_version=2,enabled=True)
        rolled=self.call('rollback',extension_id=ext['id'],expected_version=2,target_version=1);self.assertEqual(rolled['version'],3)
    def test_import_tracks_provenance_and_rejects_executable_or_secret_config(self):
        doc={'kind':'plugin','name':'Imported','spec':{'transport':'builtin','tool':'commerce_runtime_status','effect':'read'}}
        ext=self.import_package(doc,{'source':'user_json','label':'Synthetic fixture'})
        self.assertEqual(ext['provenance']['source'],'user_json')
        for key,value in [('command','touch /tmp/x'),('api_key','never-store-me')]:
            with self.assertRaises(ValueError):self.call('save',definition={**doc,'spec':{**doc['spec'],key:value}})
    def test_arbitrary_builtin_and_cross_case_reads_rejected(self):
        with self.assertRaisesRegex(ValueError,'builtin_not_allowed'):self.save(spec={'steps':[{'id':'x','uses':{'builtin':'commerce_task_create'}}]})
        ext=self.save(spec={'steps':[{'id':'x','uses':{'builtin':'commerce_organization_board'},'input':{'case_id':'other'}}]})
        test=self.call('test',extension_id=ext['id'],scope={'case_id':'mine'},idempotency_key='scope')
        self.assertEqual(self.drain(test)['error'],'extension_scope_mismatch');self.assertEqual(self.service.calls,[])
    def test_mapping_conditions_and_schema_rejection(self):
        ext=self.ready(input_schema={'type':'object','properties':{'price':{'type':'number','minimum':1}},'required':['price'],'additionalProperties':False},spec={'steps':[{'id':'calc','uses':{'builtin':'commerce_unit_economics'},'input':{'input':{'price':{'$ref':'input.price'}}},'when':{'op':'gt','left':{'$ref':'input.price'},'right':2}}],'output':{'$ref':'steps.calc'}},test_input={'price':3})
        run=self.call('run',extension_id=ext['id'],input={'price':4},idempotency_key='mapping');self.assertEqual(self.drain(run)['output'],{'total':8})
        with self.assertRaisesRegex(ValueError,'schema'):self.call('run',extension_id=ext['id'],input={'price':0},idempotency_key='bad')
    def test_dependency_is_pinned_and_edits_revoke_existing_run(self):
        dep=self.ready();root=self.ready(name='Parent',spec={'steps':[{'id':'child','uses':{'extension_id':dep['id']}}],'output':{'$ref':'steps.child'}})
        run=self.call('run',extension_id=root['id'],idempotency_key='pin')
        self.call('save',definition={**dep['definition'],'name':'Changed dependency'},expected_version=1)
        result=self.drain(run);self.assertEqual(result['status'],'cancelled');self.assertEqual(result['error'],'extension_definition_revoked')
    def test_budget_is_reserved_before_work(self):
        ext=self.ready(spec={'steps':[{'id':'a','uses':{'builtin':'commerce_runtime_status'}},{'id':'b','uses':{'builtin':'commerce_runtime_status'}}]})
        self.service.calls.clear();run=self.call('run',extension_id=ext['id'],budget={'max_steps':1},idempotency_key='budget')
        result=self.drain(run);self.assertEqual(result['status'],'failed');self.assertEqual(result['error'],'extension_budget_exhausted');self.assertEqual(len(self.service.calls),1)
    def test_cancel_does_not_execute_queued_run(self):
        ext=self.ready();self.service.calls.clear();run=self.call('run',extension_id=ext['id'],idempotency_key='cancel')
        self.call('run_cancel',run_id=run['id']);self.app.tick();self.assertEqual(self.call('run_get',run_id=run['id'])['status'],'cancelled');self.assertEqual(self.service.calls,[])
    def test_interval_is_durable_deduplicated_and_nonblocking(self):
        ext=self.ready();schedule=self.call('schedule_save',schedule={'extension_id':ext['id'],'trigger':'interval','interval_seconds':60,'input':{},'scope':{}})
        self.call('schedule_enable',schedule_id=schedule['id'],expected_revision=schedule['revision'],enabled=True)
        self.app.tick(at=1000);self.app.tick(at=1000)
        runs=self.call('run_list',extension_id=ext['id'])['runs'];self.assertEqual(sum(r.get('schedule_id')==schedule['id'] for r in runs),1)
    def test_recover_marks_inflight_write_unknown_and_never_replays(self):
        ext=self.ready();run=self.call('run',extension_id=ext['id'],idempotency_key='crash')
        with self.service.core.db() as db:
            doc=json.loads(db.execute('SELECT document FROM extension_runs WHERE id=?',(run['id'],)).fetchone()[0]);doc['status']='running';doc['inflight']={'effect':'external_write','step_id':'x'}
            db.execute('UPDATE extension_runs SET status=?,document=? WHERE id=?',('running',json.dumps(doc),run['id']))
        self.app.recover();result=self.call('run_get',run_id=run['id']);self.assertEqual(result['status'],'unknown')
        with self.assertRaisesRegex(ValueError,'cannot_resume'):self.call('run_resume',run_id=run['id'])


class RecoverySafety(RuntimeCase):
    def test_aggregate_output_budget_fails_without_stranding_running_task(self):
        ext=self.ready(spec={'steps':[{'id':'a','uses':{'builtin':'commerce_runtime_status'}},{'id':'b','uses':{'builtin':'commerce_runtime_status'}},{'id':'c','uses':{'builtin':'commerce_runtime_status'}}]})
        run=self.call('run',extension_id=ext['id'],budget={'max_output_bytes':80},idempotency_key='output-budget');result=self.drain(run)
        self.assertEqual(result['status'],'failed');self.assertEqual(result['error'],'extension_output_budget_exhausted')
    def test_recovery_resumes_only_safe_checkpoint_without_repeating_read(self):
        ext=self.ready(spec={'steps':[{'id':'a','uses':{'builtin':'commerce_runtime_status'}},{'id':'b','uses':{'builtin':'commerce_runtime_status'}}]})
        run=self.call('run',extension_id=ext['id'],idempotency_key='resume');self.service.calls.clear();self.app._process(run['id'])
        self.assertEqual(len(self.service.calls),1)
        with self.service.core.db() as db:
            doc=json.loads(db.execute('SELECT document FROM extension_runs WHERE id=?',(run['id'],)).fetchone()[0]);doc['status']='running'
            db.execute('UPDATE extension_runs SET status=?,document=? WHERE id=?',('running',json.dumps(doc),run['id']))
        self.app.recover();self.call('run_resume',run_id=run['id']);result=self.drain(run)
        self.assertEqual(result['status'],'succeeded');self.assertEqual(len(self.service.calls),2)
    def test_schedule_preserves_readable_name(self):
        ext=self.ready();value=self.call('schedule_save',schedule={'extension_id':ext['id'],'trigger':'manual','name':'Read local status'})
        self.assertEqual(value['name'],'Read local status')
    def test_shared_task_cancel_stops_extension_before_dispatch(self):
        ext=self.ready();run=self.call('run',extension_id=ext['id'],idempotency_key='shared-cancel');self.service.calls.clear()
        self.service.core.invoke('commerce_task_cancel',{'task_id':run['task_id']});result=self.drain(run)
        self.assertEqual(result['status'],'cancelled');self.assertEqual(self.service.calls,[])
    def test_non_tool_alias_cannot_bypass_public_contract(self):
        with self.assertRaises(ValueError):self.app.invoke('save',{'definition':{'kind':'plugin','name':'Bypass','spec':{'transport':'builtin','tool':'commerce_runtime_status','effect':'read'}}})

class PackageLifecycle(RuntimeCase):
    def test_preview_is_read_only(self):
        raw,provenance,preview=self.preview_package({'kind':'skill','name':'Preview only','spec':{'steps':[{'id':'status','uses':{'builtin':'commerce_runtime_status'}}]}})
        self.assertTrue(preview['can_import'])
        self.assertEqual(self.call('list')['items'],[])
        with self.service.core.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM extension_registry').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM extension_versions').fetchone()[0],0)

    def test_changed_package_cannot_import_against_an_old_preview(self):
        doc={'kind':'skill','name':'Reviewed package','spec':{'steps':[{'id':'status','uses':{'builtin':'commerce_runtime_status'}}]}}
        raw,provenance,preview=self.preview_package(doc)
        changed=json.dumps({**doc,'name':'Changed after preview'})
        with self.assertRaisesRegex(ValueError,'extension_package_preview_changed'):
            self.call('import',document=changed,provenance=provenance,expected_package_sha256=preview['package_sha256'])
        self.assertEqual(self.call('list')['items'],[])

    def test_missing_dependency_blocks_import(self):
        missing_id='ext_'+'a'*20
        doc={'kind':'skill','name':'Missing dependency','spec':{'steps':[{'id':'run','uses':{'extension_id':missing_id}}]}}
        raw,provenance,preview=self.preview_package(doc)
        self.assertFalse(preview['can_import'])
        self.assertEqual(preview['missing_dependencies'], [{'id':missing_id,'version':None,'reason':'missing_or_version_unavailable'}])
        self.assertIn('missing_dependencies',preview['warnings'])
        with self.assertRaisesRegex(ValueError,'extension_package_not_importable'):
            self.call('import',document=raw,provenance=provenance,expected_package_sha256=preview['package_sha256'])

    def test_disabled_dependencies_are_visible_and_remain_pinned(self):
        dependency=self.save('Disabled dependency')
        doc={'kind':'skill','name':'Parent','spec':{'steps':[{'id':'run','uses':{'extension_id':dependency['id']}}]}}
        _,_,preview=self.preview_package(doc)
        self.assertTrue(preview['can_import'])
        self.assertEqual(preview['dependency_pins'],{dependency['id']:1})
        self.assertEqual(preview['disabled_dependencies'],[{'id':dependency['id'],'version':1}])
        self.assertIn('disabled_dependencies',preview['warnings'])

    def test_license_is_preserved_as_declared_but_unreviewed(self):
        provenance={'source':'user_json','label':'Licensed fixture','license':'MIT','license_url':'https://spdx.org/licenses/MIT.html'}
        doc={'kind':'plugin','name':'Licensed plugin','spec':{'transport':'builtin','tool':'commerce_runtime_status','effect':'read'}}
        _,_,preview=self.preview_package(doc,provenance)
        self.assertEqual(preview['license']['status'],'declared_unreviewed')
        self.assertEqual(preview['license']['id'],'MIT')
        self.assertIn('license_unreviewed',preview['warnings'])
        imported=self.import_package(doc,provenance)
        self.assertEqual(imported['provenance']['license'],'MIT')

    def test_external_write_is_flagged_and_import_stays_disabled(self):
        doc={'kind':'plugin','name':'External action','spec':{'transport':'builtin','tool':'commerce_media_request_create','effect':'external_write'}}
        _,_,preview=self.preview_package(doc)
        self.assertEqual(preview['effects'],['external_write'])
        self.assertIn('external_write_requires_per_run_approval',preview['warnings'])
        imported=self.import_package(doc)
        self.assertFalse(imported['enabled'])
        self.assertEqual(imported['test_status'],'not_tested')
        self.assertFalse(preview['imported_enabled'])
        self.assertTrue(preview['test_required_after_import'])

    def test_dependency_version_change_changes_the_preview_hash(self):
        dependency=self.save('Dependency v1')
        doc={'kind':'skill','name':'Version-sensitive parent','spec':{'steps':[{'id':'run','uses':{'extension_id':dependency['id']}}]}}
        _,_,first=self.preview_package(doc)
        self.call('save',definition={**dependency['definition'],'name':'Dependency v2'},expected_version=dependency['version'])
        _,_,second=self.preview_package(doc)
        self.assertEqual(first['dependency_pins'][dependency['id']],1)
        self.assertEqual(second['dependency_pins'][dependency['id']],2)
        self.assertNotEqual(first['package_sha256'],second['package_sha256'])

if __name__=='__main__':unittest.main()
