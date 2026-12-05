"""Session policy and context controls; no credentials in public responses."""
from __future__ import annotations
import asyncio
import json
import time
import httpx
from fastapi import HTTPException
from pydantic import BaseModel
from typing import Literal
from ..hooks import ApprovalHook
from ..models_catalog import resolve_model_profile


class PermissionUpdate(BaseModel):
    mode: Literal['inherit','readonly','confirm','sandbox_auto']


class SessionApprovalHook(ApprovalHook):
    def __init__(self,policy,**kwargs):
        self.policy=policy
        super().__init__(**kwargs)

    async def before_tool(self,ctx,run_id,step_index,tool_call,tool):
        if tool is None:return None
        if tool.is_subagent_tool:return None  # children inherit this same policy hook
        if self.policy['readonly'] and tool.risk!='read':return 'Session is read-only'
        mode=self.policy['mode']
        if mode=='inherit':return await super().before_tool(ctx,run_id,step_index,tool_call,tool)
        if tool.risk=='read':return None
        if mode=='sandbox_auto' and getattr(tool,'effect_scope','external')=='session':return None
        # Independent hook avoids mutating policy while parallel child tools await approvals.
        guard=ApprovalHook(broker=self.broker,mode='ask',min_risk='write',timeout=self.timeout,
                           notify=self.notify,session_id=self.session_id,task_id=self.task_id)
        return await guard.before_tool(ctx,run_id,step_index,tool_call,tool)


class ContextCatalog:
    def __init__(self,transport=None):self.cache={};self.lock=asyncio.Lock();self.transport=transport
    async def resolve(self,cfg):
        model=cfg.model if cfg.provider_mode!='mock' else 'gemini-demo-mock'
        fallback=resolve_model_profile(model,custom_context_window=cfg.custom_context_window)
        result={'model':model,'context_window':fallback.context_window,
                'capacity_source':'custom' if cfg.custom_context_window else 'catalog_fallback'}
        if cfg.provider_mode=='mock':return result
        key=(cfg.base_url,model);cached=self.cache.get(key)
        if not cached or time.monotonic()-cached[0]>300:
            async with self.lock:
                cached=self.cache.get(key)
                if not cached or time.monotonic()-cached[0]>300:
                    try:
                        async with httpx.AsyncClient(timeout=3,transport=self.transport) as client:
                            r=await client.get(cfg.base_url.rstrip('/')+'/models',headers={'Authorization':'Bearer '+cfg.api_key} if cfg.api_key else {})
                            r.raise_for_status()
                            entry=next((x for x in r.json().get('data',[]) if x.get('id')==model),{})
                            capacity=entry.get('context_window') or entry.get('context_length')
                            if not isinstance(capacity,int) or capacity<=0:raise ValueError('No capacity metadata')
                            cached=(time.monotonic(),capacity,False)
                    except (httpx.HTTPError,ValueError,TypeError):
                        cached=(time.monotonic(),cached[1] if cached else None,True)
                    self.cache[key]=cached
        if cached and cached[1]:
            result['context_window']=min(cfg.custom_context_window or cached[1],cached[1])
            result['capacity_source']='gateway_cached' if cached[2] else 'gateway'
            if cfg.custom_context_window:result['capacity_source']+=':custom_capped'
        return result


class SessionControls:
    def __init__(self,app,store):
        self.app,self.store=app,store;self.catalog=ContextCatalog()
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS session_permissions(session_id TEXT PRIMARY KEY,mode TEXT NOT NULL)')

    def policy(self,sid,cfg,db=None):
        if db is None:
            with self.store.connect() as conn:return self.policy(sid,cfg,conn)
        row=db.execute('SELECT mode FROM session_permissions WHERE session_id=?',(sid,)).fetchone()
        mode=row[0] if row else 'inherit'
        readonly=cfg.file_access=='readonly' or mode=='readonly'
        reasons=[]
        if cfg.file_access=='readonly':reasons.append('实例已限制为只读')
        if not cfg.allow_code_exec:reasons.append('实例未启用代码执行')
        if not cfg.allow_network:reasons.append('实例未启用远程网络工具')
        return {'mode':mode,'readonly':readonly,'file_access':'readonly' if readonly else cfg.file_access,
                'allow_code_exec':cfg.allow_code_exec and not readonly,'allow_network':cfg.allow_network,
                'approval_mode':cfg.approval_mode,'approval_min_risk':cfg.approval_min_risk,
                'limits':reasons}

    def install(self):
        app,store=self.app,self.store
        def require(sid):
            if store.load(sid) is None:raise HTTPException(404,'Session not found')
        @app.get('/api/sessions/{sid}/permissions')
        async def get_policy(sid:str):
            require(sid)
            policy=self.policy(sid,app.state.config)
            with store.connect() as db:
                active=db.execute('SELECT payload FROM tasks WHERE session_id=? AND ended_at IS NULL ORDER BY created_at LIMIT 1',(sid,)).fetchone()
                policy['locked']=bool(active)
                if active:
                    snapshot=json.loads(active[0]).get('_permissions')
                    if snapshot:policy={**snapshot,'locked':True,'active_snapshot':True}
            policy['pending_count']=sum(r.session_id==sid for r in app.state.approvals.pending())
            return policy
        @app.put('/api/sessions/{sid}/permissions')
        async def set_policy(sid:str,payload:PermissionUpdate):
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM sessions WHERE id=?',(sid,)).fetchone():raise HTTPException(404,'Session not found')
                if db.execute('SELECT 1 FROM tasks WHERE session_id=? AND ended_at IS NULL',(sid,)).fetchone():
                    raise HTTPException(409,'请先结束当前会话的排队或运行任务，再切换权限')
                db.execute('INSERT OR REPLACE INTO session_permissions VALUES(?,?)',(sid,payload.mode))
            return await get_policy(sid)
        @app.get('/api/sessions/{sid}/context')
        async def get_context(sid:str):
            require(sid);capacity=await self.catalog.resolve(app.state.config)
            # Events also cover requests currently streaming or interrupted before step persistence.
            with store.connect() as db:
                rows=db.execute("SELECT e.payload FROM events e JOIN tasks t ON t.id=e.task_id WHERE t.session_id=? AND e.event='context_usage' ORDER BY e.seq DESC",(sid,)).fetchall()
            for row in rows:
                data=json.loads(row[0])
                if data.get('model')==capacity['model']:
                    return {**data,'stale':data['context_window']!=capacity['context_window'],'current_capacity':capacity}
            session=store.load(sid)
            for run in reversed(session.runs):
                for step in reversed(run.steps):
                    req=step.llm_request
                    if req.model!=capacity['model']:continue
                    tokens=step.llm_response.usage.input_tokens or req.context_input_tokens
                    if tokens is None:return {**capacity,'measurement':'unavailable','ratio':None}
                    return {'model':req.model,'context_window':req.context_window,'input_tokens':tokens,
                            'ratio':tokens/max(1,req.context_window),'measurement':'actual' if step.llm_response.usage.input_tokens else 'estimate',
                            'capacity_source':req.capacity_source,'timestamp':step.ended_at,'run_id':run.run_id,
                            'stale':req.context_window!=capacity['context_window'],'current_capacity':capacity}
            return {**capacity,'measurement':'unavailable','ratio':None}
