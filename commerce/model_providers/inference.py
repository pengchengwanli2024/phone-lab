"""Owned subprocess and bounded HTTP transport; never exposes server diagnostics."""
from pathlib import Path
import json,os,subprocess,sys,time

class Cancelled(Exception):pass


def invoke_json(payload,cancelled,config,instructions,max_tokens=2200,output_schema=None):
    if cancelled():raise Cancelled()
    from generative.streaming import enabled
    request={'base_url':config['base_url'],'model':config['model'],'api_key':config.get('api_key',''),'json_mode':config.get('json_mode',True),'instructions':instructions,'payload':payload,'max_tokens':max_tokens,'output_schema':output_schema}
    if enabled():request['stream']=True
    encoded=json.dumps(request,ensure_ascii=False)
    if len(encoded.encode())>150000:raise ValueError('agent_model_input_too_large')
    allowed={'PATH','HOME','TMPDIR','LANG','LC_ALL','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','SSL_CERT_FILE','SSL_CERT_DIR'}
    env={k:v for k,v in os.environ.items() if k in allowed}
    process=subprocess.Popen([sys.executable,'-I',str(Path(__file__).with_name('worker.py'))],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
    try:
        if enabled():
            from generative.process import receive
            return receive(process,encoded,cancelled,Cancelled,timeout=90)
        first=True;end=time.monotonic()+90
        while True:
            if cancelled():raise Cancelled()
            if time.monotonic()>end:raise ValueError('agent_provider_outcome_unknown')
            try:output,_=process.communicate(input=encoded if first else None,timeout=.2);break
            except subprocess.TimeoutExpired:first=False
        if len(output)>50000:raise ValueError('agent_model_response_too_large')
        try:result=json.loads(output)
        except ValueError:raise ValueError('agent_model_invalid_json') from None
        if process.returncode:raise ValueError(result.get('error','agent_provider_failed_no_automatic_retry'))
        return result
    finally:
        if process.poll() is None:
            process.terminate()
            try:process.wait(timeout=2)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=2)
        for stream in (process.stdin,process.stdout,process.stderr):
            if stream:stream.close()


def invoke(payload,cancelled,config):
    from agent_runtime.model_worker import SYSTEM
    return invoke_json(payload,cancelled,config,SYSTEM)
