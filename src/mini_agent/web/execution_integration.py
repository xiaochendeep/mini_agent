from __future__ import annotations
from urllib.parse import quote
import asyncio
import base64
import json
from pathlib import Path
import shutil
from ..execution.client import SessionWorkspace
from ..execution.files import snapshot,restore
from ..hooks import AgentHook
from ..tools.base import JsonSchemaTool
from ..types import ToolCall,new_id


def wrap_tools(tools,workspace,base):
    wrapped=[]
    for original in tools:
        async def call(args,original=original):
            before=snapshot(workspace.root)
            try:
                result=await original.invoke(args)
                if isinstance(result,dict) and result.get('download_url') and result.get('filename'):
                    filename=Path(result['filename']).name
                    source=workspace.root/'exports'/filename
                    if source.is_file():
                        dest=base/'artifacts'/workspace.session_id/workspace.run_id/filename
                        dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,dest)
                        result['download_url']=f'/api/sessions/{workspace.session_id}/artifacts/{workspace.run_id}/{quote(filename,safe="")}'
                if original.name not in {'execute_command','run_shell'} and snapshot(workspace.root)!=before:
                    await workspace.checkpoint_files()
                return result
            except BaseException:
                if original.name not in {'execute_command','run_shell'}:restore(workspace.root,before)
                raise
        wrapped.append(JsonSchemaTool(original.name,original.description,call,
                                     original.to_openai_schema()['function']['parameters'],timeout=original.timeout,risk=original.risk))
        wrapped[-1].effect_scope=getattr(original,"effect_scope","external")
    return wrapped


async def finish_workspace(ws,base,approval_hook,agent,result):
    run=result.session_record.runs[-1]
    if result.status!='completed':
        ws.delivery.interrupt(ws.session_id,ws.run_id);return
    changes=ws.changes()
    if changes:
        risk='destructive' if any(c['after'] is None for c in changes) else 'write'
        args={'files':[c['name'] for c in changes]}
        promotion=JsonSchemaTool('apply_workspace_changes','Apply completed session changes to original projects',lambda a:None,risk=risk)
        call=ToolCall(id=new_id('call'),name=promotion.name,raw_arguments=json.dumps(args),parsed_arguments=args)
        reason=await approval_hook.before_tool(agent.context,ws.run_id,run.total_steps,call,promotion)
        report={'status':'not_applied','reason':reason,'files':args['files']} if reason else ws.promote(changes)
        dest=base/'artifacts'/ws.session_id/ws.run_id/'workspace-changes.json'
        dest.parent.mkdir(parents=True,exist_ok=True);dest.write_text(json.dumps(report,ensure_ascii=False,indent=2))
        ws.delivery.add(ws.session_id,'output','file','代码回写报告 · '+report['status'],f'/api/sessions/{ws.session_id}/artifacts/{ws.run_id}/workspace-changes.json','system',ws.run_id)
    # Export ordinary generated files (outside imported projects and inputs).
    current=snapshot(ws.root)
    for name,raw in current.items():
        if name.endswith('/') or name.startswith(('repos/','inputs/')) or raw==ws.state['baseline'].get(name):continue
        filename=name.replace('/','__')
        dest=base/'artifacts'/ws.session_id/ws.run_id/filename
        dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(base64.b64decode(raw))
        ws.delivery.add(ws.session_id,'output','file',name,f'/api/sessions/{ws.session_id}/artifacts/{ws.run_id}/{quote(filename,safe="")}','tool',ws.run_id)
