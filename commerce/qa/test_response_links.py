"""Client fallback links retain exact object scope and existing authentication."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from response_links import with_workspace_link


class ResponseLinks(unittest.TestCase):
    def test_queued_research_keeps_same_task_link_without_a_candidate(self):
        result={'schema':'commerce-market-research-v1','task_id':'same-task','status':'queued','candidates':[],
                'workspace_url':'/workspace?tab=pilots&research_task_id=same-task'}
        linked=with_workspace_link('commerce_market_research_get',result,51235)
        url=linked['links']['workspace']['url']
        self.assertEqual(url,'http://127.0.0.1:51235/workspace?tab=pilots&research_task_id=same-task')
        self.assertIn(url,linked['text'])
        self.assertNotIn('links',result)

    def test_other_tools_pass_through_unchanged(self):
        result={'task_id':'same-task','status':'queued'}
        self.assertIs(with_workspace_link('commerce_task_get',result,51235),result)


if __name__=='__main__':unittest.main()
