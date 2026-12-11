"""Trusted HTTP transport metadata; domain state stays intact."""
from urllib.parse import urlencode


def with_workspace_link(tool, result, port):
    if isinstance(result,dict) and (tool.startswith('commerce_market_research_') or tool in ('commerce_copilot_get','commerce_copilot_send','commerce_task_result')):
        job=result if result.get('schema')=='commerce-market-research-v1' else result.get('research_job')
        if isinstance(job,dict) and job.get('task_id'):
            query=urlencode({'tab':'pilots','research_task_id':job['task_id']})
            url='http://127.0.0.1:'+str(port)+'/workspace?'+query
            text='研究任务 '+job['task_id']+' · '+str(job.get('status','unknown'))+'\n'
            text+='已采集 '+str(job.get('source_count',0))+' 个来源，已保存 '+str(job.get('candidate_count',0))+' 个候选。\n'
            text+=(job.get('report') or {}).get('summary','')
            text+='\n[继续同一研究任务]('+url+')（需本机授权）'
            return {**result,'links':{'workspace':{'url':url,'requires_authentication':True}},'text':text}
    return result
