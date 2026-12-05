from __future__ import annotations
import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace
import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from mini_agent.execution.files import validate,snapshot,restore
from mini_agent.execution.client import SessionWorkspace
from mini_agent.execution.service import ExecutionManager,ExecuteRequest
from mini_agent.delivery import DeliveryStore
from mini_agent.llm.responses import ResponsesProvider
from mini_agent.types import Message
from mini_agent.web.server import create_app


def b(s):return base64.b64encode(s.encode()).decode()

class FakeBackend:
    def __init__(self):self.pods={};self.calls=[];self.deleted=[]
    async def list(self):return [{'name':p,'ready':True,'deleting':False} for p in self.pods]
    async def create(self):
        p='sandbox-'+str(len(self.pods)+len(self.deleted));self.pods[p]=True;return p
    async def delete(self,p):self.pods.pop(p,None);self.deleted.append(p)
    async def execute(self,p,request):
        self.calls.append((p,request.copy()))
        if request['command']=='hang':await asyncio.sleep(100)
        return {'backend':'sandbox','exit_code':0,'stdout':'42','stderr':'','files':request['files']}


def req(**kw):return ExecuteRequest(session_id='s',operation_id='op',command='python a.py',**kw)

async def test_pool_claim_refill_reuse_cancel_and_recovery(tmp_path):
    back=FakeBackend();mgr=ExecutionManager(tmp_path,back,'unused')
    await mgr.start()
    try:
        await asyncio.sleep(.02)
        assert len(back.pods)==2
        # Explicit real execution never invokes emulation.
        a=await mgr.execute('lane/s',req(backend='sandbox'))
        first=a['sandbox_id'];assert (await mgr.status('lane/s'))['occupied']==1
        a2=await mgr.execute('lane/s',req(backend='sandbox',version=1))
        assert a2['sandbox_id']==first
        await asyncio.sleep(2.05)
        assert (await mgr.status('lane/s'))['warm_ready']==2
        await mgr.execute('lane/t',req(backend='sandbox'))
        await asyncio.sleep(2.05)
        assert len(back.pods)==4 and (await mgr.status('lane/t'))['warm_ready']==2
        task=asyncio.create_task(mgr.execute('lane/s',ExecuteRequest(session_id='s',operation_id='cancel',command='hang',backend='sandbox',version=2)))
        await asyncio.sleep(.02);await mgr.cancel('lane/s')
        assert task.cancelled() and first in back.deleted
        assert mgr.checkpoint('lane/s')['version']==2
    finally:await mgr.close()
    new=ExecutionManager(tmp_path,back,'unused');await new.start()
    assert new.checkpoint('lane/t')['version']==1
    assert not new.leases
    await new.close()

async def test_virtual_fallback_uses_original_snapshot_and_fail_closed(tmp_path):
    back=FakeBackend();mgr=ExecutionManager(tmp_path,back,'unused',enabled=False)
    async def virtual(data):return {'needs_sandbox':True,'files':{'corruption':b('bad')},'reason':'python'}
    mgr.virtual=virtual
    with pytest.raises(HTTPException,match='503'):
        await mgr.execute('lane/s',req(files={'original':b('good')}))
    assert back.calls==[]
    mgr.enabled=True;await back.create()
    out=await mgr.execute('lane/s',req(files={'original':b('good')}))
    assert back.calls[0][1]['files']=={'original':b('good')}
    assert out['fallback_reason']=='python'

async def test_checkpoint_cas_readonly_and_failure(tmp_path):
    mgr=ExecutionManager(tmp_path,FakeBackend(),'unused')
    async def virtual(data):return {'backend':'virtual','exit_code':0,'files':{'x':b('modified')}}
    mgr.virtual=virtual
    result=await mgr.execute('a/s',req(readonly=True,files={'x':b('old')}))
    assert result['exit_code']==1 and result['files']['x']==b('old')
    with pytest.raises(HTTPException):await mgr.execute('a/s',req())
    assert mgr.checkpoint('other/s')['files']=={}


def test_snapshot_rejects_links_and_paths(tmp_path):
    for name in ['../secret','/etc/passwd','.env','repo/.git/config']:
        with pytest.raises(ValueError):validate({name:b('secret')})
    (tmp_path/'link').symlink_to('/etc/passwd')
    assert snapshot(tmp_path)=={}
    restore(tmp_path,{'a.txt':b('ok')});assert not (tmp_path/'link').exists()


def test_promotion_conflict_and_recovery(tmp_path):
    project=tmp_path/'project';project.mkdir();(project/'a').write_text('old')
    ws=SessionWorkspace(tmp_path/'data','s','','',DeliveryStore(tmp_path/'refs.db'),'r')
    ws.seed([SimpleNamespace(repo_id='repo',local_path=project)],[])
    (ws.root/'repos/repo/a').write_text('new')
    changes=ws.changes();(project/'a').write_text('external')
    assert ws.promote(changes)['status']=='conflict';assert (project/'a').read_text()=='external'
    (project/'a').write_text('old');assert ws.promote(changes)['status']=='applied'
    assert (project/'a').read_text()=='new'
    ws.journal.write_text(json.dumps({'state':'applying','changes':changes}))
    ws.recover_promotion();assert (project/'a').read_text()=='old'


def test_delivery_session_uploads_and_manual_provenance(tmp_path):
    app=create_app(data_dir=tmp_path,sessions_dir=tmp_path/'sessions',memory_dir=tmp_path/'memory',repos_dir=tmp_path/'repos')
    with TestClient(app) as c:
        sid=c.post('/api/sessions',json={}).json()['session_id']
        url=f'/api/sessions/{sid}'
        f1=c.post(url+'/files',files={'file':('同名 #1.txt',b'one')}).json()
        f2=c.post(url+'/files',files={'file':('同名 #1.txt',b'two')}).json()
        assert f1['path']!=f2['path'] and c.get(f1['download_url']).content==b'one'
        assert c.post(url+'/references',json={'url':'javascript:alert(1)'}).status_code==422
        c.post(url+'/references',json={'url':'https://example.com','title':'manual'})
        refs=c.get(url+'/references').json();assert len(refs)==3
        assert all(r['provenance']=='user' for r in refs)
        c.delete(url+'/references/'+refs[0]['id']);assert c.get(f1['download_url']).status_code==200


async def test_responses_stream_and_function_roundtrip():
    seen=[]
    async def handler(request):
        seen.append(json.loads(request.content))
        response={'model':'codex/gpt-6-luna','status':'completed','output':[
            {'type':'reasoning','id':'r','encrypted_content':'opaque','summary':[]},
            {'type':'function_call','call_id':'c','name':'read_file','arguments':'{"path":"a"}'}],
            'usage':{'input_tokens':12,'output_tokens':5,'total_tokens':17,'input_tokens_details':{'cached_tokens':3}}}
        return httpx.Response(200,headers={'content-type':'text/event-stream'},text='data: '+json.dumps({'type':'response.output_text.delta','delta':'Hi'})+'\n\ndata: '+json.dumps({'type':'response.completed','response':response})+'\n\n')
    provider=ResponsesProvider('codex/gpt-6-luna','http://gateway/v1',transport=httpx.MockTransport(handler))
    deltas=[]
    async def delta(x):deltas.append(x)
    provider.on_delta=delta
    result=await provider.generate([Message(role='user',content='read')],tools=[{'type':'function','function':{'name':'read_file','parameters':{'type':'object'}}}])
    assert result.tool_calls[0].id=='c' and result.usage.cache_read_tokens==3 and deltas==['Hi']
    wire=provider.wire_messages([Message(role='assistant',response_items=result.response_items),Message(role='tool',tool_call_id='c',content='ok')])
    assert wire[0]['encrypted_content']=='opaque' and wire[-1]['type']=='function_call_output'
    assert seen[0]['tools'][0]['name']=='read_file' and 'temperature' not in seen[0]


def test_empty_directory_checkpoint_and_committed_promotion_recovery(tmp_path):
    root=tmp_path/'files';root.mkdir();(root/'empty').mkdir()
    files=snapshot(root);assert files=={'empty/':''}
    restore(root,files);assert (root/'empty').is_dir()
    ws=SessionWorkspace(tmp_path/'data','s','','',DeliveryStore(tmp_path/'refs.db'),'r')
    target=tmp_path/'project.py';target.write_text('new')
    ws.journal.write_text(json.dumps({'state':'committed','changes':[{'name':'repos/r/project.py','target':str(target),'before':b('old'),'after':b('new')}]}))
    ws.recover_promotion()
    assert json.loads(ws.meta.read_text())['baseline']['repos/r/project.py']==b('new')
    assert target.read_text()=='new' and not ws.journal.exists()

async def test_responses_cancel_closes_stream():
    entered=asyncio.Event();closed=asyncio.Event()
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            entered.set()
            await asyncio.sleep(100)
            yield b''
        async def aclose(self):closed.set()
    async def respond(request):return httpx.Response(200,headers={'content-type':'text/event-stream'},stream=Stream())
    provider=ResponsesProvider('codex/gpt-6-luna','http://mock/v1',transport=httpx.MockTransport(respond))
    task=asyncio.create_task(provider.generate([Message(role='user',content='test')]))
    await entered.wait();task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert closed.is_set()


def test_promotion_rechecks_parent_after_approval_wait(tmp_path):
    project=tmp_path/'project';(project/'dir').mkdir(parents=True);(project/'dir/a').write_text('old')
    outside=tmp_path/'outside';outside.mkdir();(outside/'a').write_text('old')
    ws=SessionWorkspace(tmp_path/'data','s','','',DeliveryStore(tmp_path/'refs.db'),'r')
    ws.seed([SimpleNamespace(repo_id='r',local_path=project)],[])
    (ws.root/'repos/r/dir/a').write_text('new');changes=ws.changes()
    (project/'dir/a').unlink();(project/'dir').rmdir();(project/'dir').symlink_to(outside,target_is_directory=True)
    with pytest.raises(ValueError):ws.promote(changes)
    assert (outside/'a').read_text()=='old'
