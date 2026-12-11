"""Three real stdio clients read one isolated capability registry and run."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import test_paos_mcp as transport

ROOT=Path(__file__).resolve().parents[1]


class CapabilityMCP(unittest.TestCase):
    call=classmethod(transport.AdoptionMCP.call.__func__)
    mcp=transport.AdoptionMCP.mcp
    rpc=transport.AdoptionMCP.rpc

    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory();cls.state=Path(cls.tmp.name)
        cls.token='synthetic-capability-mcp';(cls.state/'auth.token').write_text(cls.token)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));cls.port=sock.getsockname()[1]
        cls.env={**os.environ,'COMMERCE_STATE':str(cls.state),'COMMERCE_PORT':str(cls.port)}
        cls.process=subprocess.Popen([sys.executable,str(ROOT/'qa/fixture_extensible_runtime.py')],env=cls.env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        for _ in range(150):
            try:
                if cls.call('commerce_media_provider_catalog',{})['profiles']:break
            except (OSError,ValueError,FileNotFoundError):pass
            time.sleep(.05)
        else:raise AssertionError('isolated capability server unavailable')

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate();cls.process.wait(timeout=10);cls.process.stderr.close();cls.tmp.cleanup()

    def test_client_discovery_and_shared_immutable_identity(self):
        entry=self.call('commerce_extension_save',{'definition':{'kind':'skill','name':'Synthetic shared read','spec':{'steps':[{'id':'models','uses':{'builtin':'commerce_model_list'}}]}}})
        run=self.call('commerce_extension_test',{'extension_id':entry['id'],'idempotency_key':'same-test'})
        for _ in range(60):
            result=self.call('commerce_extension_run_get',{'run_id':run['id']})
            if result['status']=='succeeded':break
            time.sleep(.05)
        self.assertEqual(result['status'],'succeeded')
        profiles=None
        for client in ('codex','hermes','harness'):
            with self.subTest(client=client),self.mcp(client) as process:
                tools={t['name']:t for t in self.rpc(process,'tools/list',{})['result']['tools']}
                for name in ('commerce_extension_list','commerce_extension_get','commerce_extension_run_get','commerce_media_provider_catalog','commerce_media_provider_jobs','commerce_copilot_capabilities','commerce_copilot_capability_check','commerce_protocol_status','commerce_model_runtime_status','commerce_model_evaluation_get','commerce_model_evaluation_list','commerce_model_evaluation_run_catalog','commerce_fulfillment_list','commerce_fulfillment_get','commerce_product_identity_get','commerce_product_identity_list','commerce_product_identity_targets','commerce_skills_evaluation_get','commerce_skills_evaluation_list','commerce_memory_evaluation_get','commerce_memory_evaluation_list'):
                    self.assertTrue(tools[name]['annotations']['readOnlyHint'])
                for name in ('commerce_extension_run','commerce_extension_schedule_run','commerce_media_provider_generate'):
                    self.assertTrue(tools[name]['annotations']['openWorldHint']);self.assertFalse(tools[name]['annotations']['readOnlyHint'])
                self.assertNotIn('commerce_extension_credentials',tools);self.assertNotIn('commerce_media_provider_configure',tools)
                def call(name,args):
                    value=self.rpc(process,'tools/call',{'name':name,'arguments':args})['result'];self.assertFalse(value.get('isError'),str(value));return value['structuredContent']
                current=call('commerce_extension_run_get',{'run_id':run['id']});self.assertEqual(current['task_id'],run['task_id']);self.assertEqual(current['output'],result['output'])
                catalog=call('commerce_media_provider_catalog',{})
                ids=[p['id'] for p in catalog['profiles']]
                if profiles is None:profiles=ids
                self.assertEqual(ids,profiles)
                capabilities=call('commerce_copilot_capabilities',{'context':{'module':'overview','demo':True},'limit':30})
                self.assertEqual(capabilities['schema'],'commerce-copilot-capabilities-v1')
                self.assertEqual({row['kind'] for row in capabilities['items'] if row['kind']=='executor'},{'executor'})
                self.assertFalse(capabilities['external_execution_allowed'])
                inventory=call('commerce_protocol_status',{})
                catalog_id=inventory['a2ui']['supported'][0]['catalog_id']
                protocols=call('commerce_protocol_status',{'client':{'mcp_version':'2025-11-25','a2ui_version':'1.0','a2ui_catalog_id':catalog_id,'a2a_version':'0.3.0','native_rendering':False}})
                self.assertEqual(protocols['mcp']['selected_version'],'2025-11-25')
                self.assertEqual(protocols['a2a']['selected_version'],'0.3.0')
                runtime=call('commerce_model_runtime_status',{})
                self.assertFalse(runtime['external_execution_allowed'])
                self.assertFalse(runtime['system']['credential_values_exposed'])
                evaluations=call('commerce_skills_evaluation_list',{'limit':10})
                self.assertFalse(evaluations['independent_business_acceptance'])
                memory_evaluations=call('commerce_memory_evaluation_list',{'limit':10})
                self.assertFalse(memory_evaluations['external_execution_allowed'])
                model_evaluations=call('commerce_model_evaluation_list',{'limit':10})
                self.assertFalse(model_evaluations['external_execution_allowed'])


if __name__=='__main__':unittest.main()
