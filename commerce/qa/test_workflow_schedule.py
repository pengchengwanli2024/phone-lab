"""Opt-in workflow scheduling requests only bounded local operations."""
import copy
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parent)]
from fixture_product_workspace import seed
from service import Commerce


class WorkflowScheduleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=Commerce(self.temp.name)
        self.case_id=seed(self.app)
        self.plan=self.app.invoke('commerce_workflow_plan_get',{'case_id':self.case_id})

    def tearDown(self):
        self.app.autonomy.stop()
        self.app.agent_runtime.stop()
        self.temp.cleanup()

    def task(self,key='scheduled',parameters=None,kind='analysis'):
        return self.app.core.invoke('commerce_task_create',{
            'idempotency_key':key,'kind':kind,'input':{
                'title':'Synthetic scheduled local operation','organization_case':self.case_id,'demo':True,
                'parameters':parameters or {'currency':'CNY','price':100,'purchase_cost':30,'domestic_shipping':5,'packaging':2,'fulfillment_cost':8,'electronic_fee':1,'commission_rate':0.1,'payment_rate':0.02,'return_rate':0.03,'ad_rate':0.04},
            }})

    def ready_plan(self,task,operation='unit_economics'):
        payload=copy.deepcopy(self.plan['payload'])
        payload['steps'][0].update(task_id=task['id'],success_criteria='Local calculation has a terminal receipt',local_operation=operation)
        return self.app.invoke('commerce_workflow_plan_save',{
            'case_id':self.case_id,'payload':payload,'expected_revision':self.plan['revision'],
            'expected_source_sha256':self.plan['source_sha256']})

    def policy(self,plan,max_runs_per_day=2):
        return self.app.invoke('commerce_workflow_schedule_configure',{
            'case_id':self.case_id,'expected_plan_revision':plan['revision'],
            'expected_source_sha256':plan['source_sha256'],'max_runs_per_day':max_runs_per_day,'expected_revision':0})

    def test_policy_is_disabled_by_default_and_requests_one_local_task(self):
        task=self.task();plan=self.ready_plan(task);policy=self.policy(plan)
        self.assertFalse(policy['enabled'])
        disabled=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':policy['id']})
        self.assertEqual(disabled['reason'],'policy_disabled')
        self.assertEqual(self.app.autonomy.result(task['id'])['execution'],None)
        enabled=self.app.invoke('commerce_workflow_schedule_enable',{'policy_id':policy['id'],'expected_revision':policy['revision'],'enabled':True})
        self.assertTrue(enabled['active'])
        first=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':policy['id']})
        self.assertEqual(first['reason'],'requested_local_operation')
        self.assertEqual(first['requested']['status'],'requested')
        self.assertIsNotNone(self.app.autonomy.result(task['id'])['execution'])
        second=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':policy['id']})
        self.assertEqual(second['reason'],'work_in_flight')
        self.app.autonomy.work(time.time())
        settled=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':policy['id']})
        self.assertEqual(settled['view']['policies'][0]['dispatches'][0]['status'],'completed')
        with self.app.core.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM task_runs WHERE task_id=?',(task['id'],)).fetchone()[0],1)

    def test_enabled_schedule_is_picked_up_by_the_autonomy_tick(self):
        task=self.task();plan=self.ready_plan(task);policy=self.policy(plan)
        enabled=self.app.invoke('commerce_workflow_schedule_enable',{'policy_id':policy['id'],'expected_revision':policy['revision'],'enabled':True})
        self.assertTrue(enabled['active'])
        self.app.autonomy.tick(at=time.time(),collect=False)
        result=self.app.autonomy.result(task['id'])
        self.assertEqual(result['task']['status'],'completed')
        self.assertEqual(result['execution']['operation'],'unit_economics')
        schedule=self.app.invoke('commerce_workflow_schedule_get',{'case_id':self.case_id})['policies'][0]
        self.assertEqual(schedule['dispatches'][0]['status'],'requested')
        self.assertTrue(schedule['local_only'])
        self.assertFalse(schedule['external_execution_allowed'])

    def test_plan_change_disables_the_bound_schedule_before_any_request(self):
        task=self.task();plan=self.ready_plan(task);policy=self.policy(plan)
        enabled=self.app.invoke('commerce_workflow_schedule_enable',{'policy_id':policy['id'],'expected_revision':policy['revision'],'enabled':True})
        changed=copy.deepcopy(plan['payload']);changed['goal']='Synthetic changed goal'
        revised=self.app.invoke('commerce_workflow_plan_save',{'case_id':self.case_id,'payload':changed,'expected_revision':plan['revision'],'expected_source_sha256':plan['source_sha256']})
        outcome=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':enabled['id']})
        self.assertEqual(outcome['reason'],'plan_changed')
        current=self.app.invoke('commerce_workflow_schedule_get',{'case_id':self.case_id})['policies'][0]
        self.assertFalse(current['enabled']);self.assertFalse(current['plan_current']);self.assertEqual(current['halted_reason'],'plan_changed')
        self.assertEqual(self.app.autonomy.result(task['id'])['execution'],None)
        self.assertGreater(revised['revision'],plan['revision'])

    def test_invalid_task_input_is_recorded_without_repeating_the_request(self):
        task=self.task(kind='draft',parameters={})
        plan=self.ready_plan(task);policy=self.policy(plan)
        enabled=self.app.invoke('commerce_workflow_schedule_enable',{'policy_id':policy['id'],'expected_revision':policy['revision'],'enabled':True})
        first=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':enabled['id']})
        self.assertEqual(first['requested']['status'],'waiting_input')
        self.assertEqual(first['requested']['error'],'calculation_parameters_required')
        second=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':enabled['id']})
        self.assertEqual(second['reason'],'nothing_ready')
        with self.app.core.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM workflow_schedule_dispatches').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM task_runs').fetchone()[0],0)

    def test_unknown_local_receipt_blocks_further_requests(self):
        task=self.task();plan=self.ready_plan(task);policy=self.policy(plan)
        enabled=self.app.invoke('commerce_workflow_schedule_enable',{'policy_id':policy['id'],'expected_revision':policy['revision'],'enabled':True})
        self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':enabled['id']})
        with self.app.core.db() as db:
            db.execute('UPDATE tasks SET status=? WHERE id=?',('unknown',task['id']))
        first=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':enabled['id']})
        second=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':enabled['id']})
        self.assertEqual(first['reason'],'unknown_requires_check')
        self.assertEqual(second['reason'],'unknown_requires_check')
        with self.app.core.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM workflow_schedule_dispatches').fetchone()[0],1)

    def test_daily_limit_stops_the_next_independent_local_request(self):
        first_task=self.task('first')
        second_task=self.task('second')
        payload=copy.deepcopy(self.plan['payload'])
        payload['steps'][0].update(task_id=first_task['id'],success_criteria='First local receipt',local_operation='unit_economics')
        payload['steps'].append({'id':'step_second','title':'Second independent local step','task_id':second_task['id'],
                                 'success_criteria':'Second local receipt','local_operation':'unit_economics'})
        payload['graph']['positions']['step_second']={'x':40,'y':650}
        plan=self.app.invoke('commerce_workflow_plan_save',{'case_id':self.case_id,'payload':payload,
            'expected_revision':self.plan['revision'],'expected_source_sha256':self.plan['source_sha256']})
        policy=self.policy(plan,max_runs_per_day=1)
        enabled=self.app.invoke('commerce_workflow_schedule_enable',{'policy_id':policy['id'],'expected_revision':policy['revision'],'enabled':True})
        first=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':enabled['id']})
        self.assertEqual(first['requested']['task_id'],first_task['id'])
        self.app.autonomy.work(time.time())
        limited=self.app.invoke('commerce_workflow_schedule_advance',{'policy_id':enabled['id']})
        self.assertEqual(limited['reason'],'daily_limit')
        self.assertEqual(self.app.autonomy.result(second_task['id'])['execution'],None)

    def test_schedule_tools_are_registered_and_reads_are_read_only(self):
        import mcp_server
        from service import TOOLS
        names={row[0] for row in TOOLS}
        self.assertTrue({'commerce_workflow_schedule_get','commerce_workflow_schedule_configure','commerce_workflow_schedule_enable','commerce_workflow_schedule_advance'}<=names)
        self.assertIn('commerce_workflow_schedule_get',mcp_server.CONTROL_READ_ONLY)
        self.assertFalse(self.app.invoke('commerce_workflow_schedule_get',{})['local_only'] is False)
        self.assertFalse(self.app.invoke('commerce_workflow_schedule_get',{})['external_execution_allowed'])


if __name__=='__main__':
    unittest.main()
