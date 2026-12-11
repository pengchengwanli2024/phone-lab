"""No tools or project imports. One explicitly configured compatible HTTP request."""
import ipaddress,json,socket,sys,urllib.request,urllib.error
from urllib.parse import urlsplit

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def _usage(raw):
    if not isinstance(raw,dict):return None
    out={}
    for key in ('prompt_tokens','completion_tokens','total_tokens','input_tokens','output_tokens','cached_input_tokens'):
        val=raw.get(key)
        if type(val) is int and 0<=val<=10**12:out[key]=val
    if 'prompt_tokens' not in out and 'input_tokens' in out:out['prompt_tokens']=out['input_tokens']
    if 'completion_tokens' not in out and 'output_tokens' in out:out['completion_tokens']=out['output_tokens']
    if 'total_tokens' not in out and 'prompt_tokens' in out and 'completion_tokens' in out:
        out['total_tokens']=out['prompt_tokens']+out['completion_tokens']
    return out or None

def main():
    data=json.load(sys.stdin);url=data['base_url']+'/chat/completions';host=urlsplit(url).hostname
    handlers=[NoRedirect()]
    try:local=host=='localhost' or ipaddress.ip_address(host).is_private
    except ValueError:local=False
    if local:handlers.append(urllib.request.ProxyHandler({}))
    body={'model':data['model'],'stream':bool(data.get('stream')),'max_tokens':data['max_tokens'],'temperature':0,'tools':[],
          'messages':[{'role':'system','content':data['instructions']},{'role':'user','content':json.dumps(data['payload'],ensure_ascii=False)}]}
    if body['stream']:body['stream_options']={'include_usage':True}
    if data.get('output_schema'):body['response_format']={'type':'json_schema','json_schema':{'name':'commerce_decision','strict':True,'schema':data['output_schema']}}
    elif data['json_mode']:body['response_format']={'type':'json_object'}
    headers={'Content-Type':'application/json'}
    if data['api_key']:headers['Authorization']='Bearer '+data['api_key']
    request=urllib.request.Request(url,data=json.dumps(body,ensure_ascii=False).encode(),headers=headers)
    try:
        with urllib.request.build_opener(*handlers).open(request,timeout=65) as response:
            if data.get('stream') and 'text/event-stream' in response.headers.get('Content-Type',''):
                print(json.dumps({'stream_mode':'provider_deltas'}),flush=True)
                parts=[];total=0;stopped=False;done=False;reported='';stream_usage=None
                for line in response:
                    total+=len(line)
                    if total>1000000 or len(line)>262144:raise ValueError('agent_model_response_too_large')
                    if not line.startswith(b'data:'):continue
                    event=line[5:].strip()
                    if event==b'[DONE]':done=True;break
                    try:event=json.loads(event)
                    except ValueError:raise ValueError('agent_model_invalid_json') from None
                    if event.get('error'):raise ValueError('agent_provider_outcome_unknown')
                    reported=str(event.get('model',reported))[:160]
                    if _usage(event.get('usage')):stream_usage=_usage(event.get('usage'))
                    for choice in event.get('choices',[]):
                        if choice.get('index',0)!=0:continue
                        delta=choice.get('delta',{})
                        if delta.get('tool_calls') or delta.get('function_call'):raise ValueError('agent_provider_unexpected_tool')
                        chunk=delta.get('content')
                        if chunk is not None:
                            if not isinstance(chunk,str):raise ValueError('agent_model_invalid_json')
                            parts.append(chunk)
                            if sum(map(len,parts))>40000:raise ValueError('agent_model_response_too_large')
                            print(json.dumps({'delta':chunk},ensure_ascii=False),flush=True)
                        reason=choice.get('finish_reason')
                        if reason in ('length','content_filter'):raise ValueError('agent_model_invalid_json')
                        if reason=='stop':stopped=True
                if not done or not stopped:raise ValueError('agent_provider_outcome_unknown')
                raw=json.dumps({'model':reported,'choices':[{'message':{'content':''.join(parts)},'finish_reason':'stop'}],**({'usage':stream_usage} if stream_usage else {})}).encode()
            else:
                if data.get('stream'):print(json.dumps({'stream_mode':'provider_final_only'}),flush=True)
                raw=response.read(262145)
    except (TimeoutError,socket.timeout):raise ValueError('agent_provider_outcome_unknown') from None
    except urllib.error.HTTPError as error:
        error.close();raise ValueError('agent_provider_request_rejected') from None
    except urllib.error.URLError as error:
        raise ValueError('agent_provider_outcome_unknown' if isinstance(error.reason,(TimeoutError,socket.timeout)) else 'agent_provider_unavailable') from None
    if len(raw)>262144:raise ValueError('agent_model_response_too_large')
    try:
        value=json.loads(raw);choice=value['choices'][0];message=choice['message']
        if choice.get('finish_reason') in ('length','content_filter'):raise ValueError()
        if message.get('tool_calls') or message.get('function_call'):raise ValueError('agent_provider_unexpected_tool')
        text=message['content']
        if not isinstance(text,str) or len(text)>40000:raise ValueError()
        text=text.strip()
        if text.startswith('```') and text.endswith('```'):text=text.split('\n',1)[1].rsplit('```',1)[0].strip()
        decision=json.loads(text)
        if not isinstance(decision,dict):raise ValueError()
    except (KeyError,IndexError,TypeError,ValueError) as error:
        if str(error)=='agent_provider_unexpected_tool':raise
        raise ValueError('agent_model_invalid_json') from None
    usage=_usage(value.get('usage'))
    print(json.dumps({'decision':decision,'provider':'openai_compatible','model':data['model'],'reported_model':str(value.get('model',''))[:160],**({'usage':usage} if usage else {})},ensure_ascii=False))

if __name__=='__main__':
    try:main()
    except Exception as error:
        code=str(error) if isinstance(error,ValueError) and str(error).startswith('agent_') else 'agent_provider_unavailable'
        print(json.dumps({'error':code}));sys.exit(1)
