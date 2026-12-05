import asyncio,json
from types import SimpleNamespace
import httpx,pytest
from fastapi.testclient import TestClient
from mini_agent.web.server import create_app,RuntimeConfig
from mini_agent.web.session_controls import SessionApprovalHook,ContextCatalog
from mini_agent.hooks import ApprovalBroker
from mini_agent.tools.base import JsonSchemaTool
from mini_agent.types import ToolCall,AgentContext
from mini_agent.web.execution_integration import wrap_tools


def make_app(tmp):
    return create_app(data_dir=tmp,sessions_dir=tmp/'sessions',memory_dir=tmp/'memory',repos_dir=tmp/'repos')


def test_permissions_are_session_scoped_persistent_and_admitted_atomically(tmp_path):
    app=make_app(tmp_path)
    with TestClient(app) as c:
        a=c.post('/api/sessions',json={}).json()['session_id'];b=c.post('/api/sessions',json={}).json()['session_id']
        p=f'/api/sessions/{a}/permissions'
        assert c.get(p).json()['mode']=='inherit'
        assert c.put(p,json={'mode':'sandbox_auto'}).status_code==200
        assert c.get(f'/api/sessions/{b}/permissions').json()['mode']=='inherit'
        # Runtime resolver runs within admission transaction; queued snapshot survives later defaults.
        store=app.state.runs.store
        with store.connect() as db:
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)",('busy',a,'q','f','{}','queued','now',None,None))
        assert c.put(p,json={'mode':'readonly'}).status_code==409
        with store.connect() as db:db.execute("UPDATE tasks SET status='cancelled',ended_at='now' WHERE id='busy'")
        assert c.put(p,json={'mode':'readonly'}).json()['allow_code_exec'] is False
        assert c.put(p,json={'mode':'unknown'}).status_code==422
    with TestClient(make_app(tmp_path)) as c:
        assert c.get(p).json()['mode']=='readonly'


@pytest.mark.parametrize('mode,scope,risk,expected',[
 ('readonly','session','write','denied'),('readonly','external','read','allowed'),
 ('sandbox_auto','session','write','allowed'),('sandbox_auto','session','destructive','allowed'),
 ('sandbox_auto','external','write','approval'),('sandbox_auto','external','destructive','approval'),
 ('confirm','session','write','approval'),('confirm','external','read','allowed')])
async def test_policy_enforces_tool_effects(mode,scope,risk,expected):
    broker=ApprovalBroker();notices=[]
    async def notice(req):notices.append(req);broker.resolve(req.approval_id,True)
    guard=SessionApprovalHook({'mode':mode,'readonly':mode=='readonly'},broker=broker,notify=notice)
    t=JsonSchemaTool('sample','sample',lambda a:{},risk=risk);t.effect_scope=scope
    outcome=await guard.before_tool(AgentContext(), 'r',1,ToolCall(id='c',name='sample'),t)
    if expected=='approval':assert notices and outcome is None
    elif expected=='denied':assert outcome and not notices
    else:assert outcome is None and not notices


async def test_unknown_tools_memory_and_promotion_default_external():
    guard=SessionApprovalHook({'mode':'sandbox_auto','readonly':False},timeout=.01)
    for name in ['remote_mcp_write','memory_write','apply_workspace_changes']:
        t=JsonSchemaTool(name,name,lambda a:{},risk='write')
        assert await guard.before_tool(AgentContext(),'r',1,ToolCall(id='c',name=name),t)


async def test_context_capacity_uses_current_gateway_value_cache_and_custom_cap():
    hits=[]
    def respond(req):hits.append(req);return httpx.Response(200,json={'data':[{'id':'codex/gpt-6-luna','context_window':272000,'max_context_window':872000}]})
    catalog=ContextCatalog(httpx.MockTransport(respond));cfg=RuntimeConfig(provider_mode='responses',model='codex/gpt-6-luna',base_url='http://test/v1')
    assert (await catalog.resolve(cfg))['context_window']==272000
    cfg.custom_context_window=500000
    assert (await catalog.resolve(cfg))['context_window']==272000 and len(hits)==1
    cfg.custom_context_window=100000
    assert (await catalog.resolve(cfg))['context_window']==100000
    key=(cfg.base_url,cfg.model);catalog.cache[key]=(0,272000,False)
    catalog.transport=httpx.MockTransport(lambda req:httpx.Response(503))
    assert (await catalog.resolve(cfg))['capacity_source'].startswith('gateway_cached')


def test_context_endpoint_uses_one_request_and_handles_no_data(tmp_path):
    app=make_app(tmp_path)
    with TestClient(app) as c:
        sid=c.post('/api/sessions',json={}).json()['session_id'];path=f'/api/sessions/{sid}/context'
        initial=c.get(path).json();assert initial['ratio'] is None
        store=app.state.runs.store
        with store.connect() as db:db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)",('r',sid,'q','f','{}','completed','now','then',None))
        value={'model':initial['model'],'context_window':1000,'input_tokens':200,'ratio':.2,'measurement':'actual','capacity_source':'test','timestamp':'now'}
        store.append_event('r','context_usage',value)
        result=c.get(path).json();assert result['ratio']==.2 and result['context_window']==1000 and result['stale']
        c.post('/api/config',json={'provider_mode':'openai_compat','model':'another','base_url':'http://127.0.0.1:1/v1'})
        assert c.get(path).json()['ratio'] is None


def test_admission_keeps_permission_snapshot_and_duplicate_request(tmp_path):
    app=make_app(tmp_path)
    with TestClient(app) as c:
        sid=c.post('/api/sessions',json={}).json()['session_id'];url=f'/api/sessions/{sid}'
        c.put(url+'/permissions',json={'mode':'readonly'})
        body={'message':'hello','request_id':'same'}
        first=c.post(url+'/runs',json=body).json()
        assert json.loads(first['payload'])['_permissions']['readonly'] is True
        c.post('/api/config',json={'approval_mode':'auto'})
        second=c.post(url+'/runs',json=body).json()
        assert first['id']==second['id']
        assert json.loads(second['payload'])['_permissions']['approval_mode']=='ask'


def test_mock_run_emits_actual_and_estimated_context(tmp_path):
    app=make_app(tmp_path)
    with TestClient(app) as c:
        sid=c.post('/api/sessions',json={}).json()['session_id']
        task=c.post(f'/api/sessions/{sid}/runs',json={'message':'hello'}).json()
        events=c.get(f"/api/runs/{task['id']}/events").text
        assert 'event: context_usage' in events
        assert '"measurement": "estimate"' in events
        context=c.get(f'/api/sessions/{sid}/context').json()
        assert context['input_tokens']>0 and context['model']=='gemini-demo-mock'


def test_scope_survives_wrapping_and_renaming(tmp_path):
    tool=JsonSchemaTool('write_file','write',lambda a:{},risk='write');tool.effect_scope='session'
    wrapped=wrap_tools([tool],SimpleNamespace(root=tmp_path),tmp_path)[0]
    assert wrapped.effect_scope=='session'
    assert wrapped.renamed('renamed').effect_scope=='session'
