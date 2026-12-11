import copy,sys,tempfile,unittest
from pathlib import Path
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
from service import Commerce
from fixture_product_workspace import seed

class WorkflowVersionTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.app=Commerce(self.tmp.name);self.cid=seed(self.app)
    def tearDown(self):self.app.agent_runtime.stop();self.tmp.cleanup()
    def test_legacy_and_graph_edits_share_immutable_typed_versions_without_task_replay(self):
        get=lambda:self.app.invoke('commerce_workflow_plan_get',{'case_id':self.cid})
        first=get();self.assertEqual(len(first.get('versions',[])),1)
        tasks=self.app.core.invoke('commerce_task_list',{})['tasks'];plan=copy.deepcopy(first['payload']);plan['goal']='Synthetic revised goal'
        second=self.app.invoke('commerce_workflow_plan_save',dict(case_id=self.cid,payload=plan,expected_revision=first['revision'],expected_source_sha256=first['source_sha256']))
        self.assertEqual(len(second['versions']),2);self.assertEqual(second['versions'][1]['payload'],first['payload'])
        self.assertTrue(all('graph'in v['payload']for v in second['versions']))
        restored=self.app.invoke('commerce_workflow_plan_save',dict(case_id=self.cid,payload=second['versions'][1]['payload'],expected_revision=second['revision'],expected_source_sha256=second['source_sha256']))
        self.assertEqual(restored['payload'],first['payload']);self.assertEqual(len(restored['versions']),3)
        self.assertEqual(self.app.core.invoke('commerce_task_list',{})['tasks'],tasks)
    def test_conflict_or_invalid_dag_leaves_history_unchanged(self):
        get=lambda:self.app.invoke('commerce_workflow_plan_get',{'case_id':self.cid})
        first=get();plan=copy.deepcopy(first['payload']);ident=plan['steps'][0]['id'];plan['graph']['edges']=[{'from':ident,'to':ident}]
        args=dict(case_id=self.cid,payload=plan,expected_revision=first['revision'],expected_source_sha256=first['source_sha256'])
        with self.assertRaises(ValueError):self.app.invoke('commerce_workflow_plan_save',args)
        self.assertEqual(get(),first)
        with self.app.core.db()as db:db.execute("UPDATE org_artifacts SET sha='invalid'WHERE kind='workflow_plan_version'")
        with self.assertRaisesRegex(ValueError,'workspace_plan_version_integrity'):get()
    def test_plan_progress_separates_completed_ready_blocked_and_unlinked_steps(self):
        get=lambda:self.app.invoke('commerce_workflow_plan_get',{'case_id':self.cid})
        first=get()
        tasks=[]
        for key,title in [('done','Synthetic completed step'),('next','Synthetic ready step')]:
            tasks.append(self.app.core.invoke('commerce_task_create',{'idempotency_key':'workflow-'+key,'kind':'analysis','input':{'title':title,'organization_case':self.cid,'demo':True}}))
        with self.app.core.db() as db:
            db.execute('UPDATE tasks SET status=? WHERE id=?',('completed',tasks[0]['id']))
            db.execute('UPDATE tasks SET status=? WHERE id=?',('queued',tasks[1]['id']))
        plan={'goal':'Synthetic ordered delivery','steps':[
            {'id':'evidence','title':'核对来源','task_id':tasks[0]['id'],'success_criteria':'Current source reviewed'},
            {'id':'cost','title':'完成测算','task_id':tasks[1]['id'],'success_criteria':'Cost inputs reconciled'},
            {'id':'handoff','title':'交接交付包'},
        ],'graph':{'edges':[{'from':'evidence','to':'cost'},{'from':'cost','to':'handoff'}],'positions':{'evidence':{'x':0,'y':0},'cost':{'x':1,'y':0},'handoff':{'x':2,'y':0}}}}
        saved=self.app.invoke('commerce_workflow_plan_save',dict(case_id=self.cid,payload=plan,expected_revision=first['revision'],expected_source_sha256=first['source_sha256']))
        rows={row['id']:row for row in saved['progress']['steps']}
        self.assertEqual(rows['evidence']['state'],'completed')
        self.assertEqual(rows['cost']['state'],'ready')
        self.assertEqual(rows['handoff']['state'],'blocked')
        self.assertEqual(rows['handoff']['blocked_by'],['cost'])
        self.assertEqual(saved['progress']['next_ready_step_ids'],['cost'])
        self.assertTrue(saved['progress']['can_advance'])
        self.assertEqual(saved['progress']['execution_mode'],'existing_tasks_only')
        self.assertFalse(saved['progress']['actions_enabled'])
        with self.app.core.db() as db:db.execute('UPDATE tasks SET status=? WHERE id=?',('completed',tasks[1]['id']))
        advanced=get();rows={row['id']:row for row in advanced['progress']['steps']}
        self.assertEqual(rows['handoff']['state'],'needs_task')
        self.assertEqual(advanced['progress']['next_ready_step_ids'],[])
        self.assertFalse(advanced['progress']['can_advance'])

if __name__=='__main__':unittest.main()
