"""Run in the manager Pod; exercises only uniquely named verification sessions."""
import asyncio,base64,json,uuid
from pathlib import Path
import httpx

def b(value):return base64.b64encode(value.encode()).decode()
async def main():
    tokens=json.loads(Path('/identity/tokens.json').read_text())
    prefix='verify_'+uuid.uuid4().hex[:10]
    sessions=[prefix+'_'+str(i) for i in range(3)]
    state={s:{'version':0,'files':{}} for s in sessions}
    async with httpx.AsyncClient(base_url='http://127.0.0.1:8080',headers={'Authorization':'Bearer '+tokens['main']},timeout=150) as c:
        async def status(s):return (await c.get('/sessions/'+s+'/status')).json()
        async def execute(s,command,**kw):
            r=await c.post('/execute',json={'session_id':s,'operation_id':uuid.uuid4().hex,'command':command,**state[s],**kw})
            r.raise_for_status();result=r.json();state[s]={k:result[k] for k in ['version','files']};return result
        async def warm():
            for _ in range(80):
                p=await status(sessions[0])
                if p['warm_ready']==2:return p
                await asyncio.sleep(.25)
            raise AssertionError(p)
        try:
            assert (await warm())['enabled']
            s,t,u=sessions
            r=await execute(s,'printf "b\\na\\nb\\n" | sort | uniq > result; cat result')
            assert r['backend']=='virtual' and r['stdout']=='a\nb\n'
            r=await execute(s,"echo once >> marker; python -c \"from pathlib import Path; print(Path('marker').read_text())\"")
            assert r['backend']=='sandbox' and r['files']['marker']==b('once\n'),r
            first=r['sandbox_id'];assert (await warm())['occupied']==1
            r=await execute(s,"node -e \"require('fs').writeFileSync('node.txt','node-ok');console.log(6*7)\"")
            assert r['sandbox_id']==first and r['stdout']=='42\n' and r['files']['node.txt']==b('node-ok')
            r=await execute(s,'python -m pytest --version',purpose='test')
            assert r['backend']=='sandbox' and r['exit_code']==0
            r=await execute(s,'echo build-check',purpose='build')
            assert r['backend']=='sandbox' and r['stdout']=='build-check\n'
            r=await execute(s,'echo modified > result',readonly=True)
            assert r['exit_code']!=0 and r['files']['result']==b('a\nb\n')
            r=await execute(s,'echo unfinished > result; sleep 5',backend='sandbox',timeout=1)
            assert r['exit_code']==124 and r['files']['result']==b('a\nb\n')
            r=await execute(t,"python -c \"import os;print(os.path.exists('marker'))\"")
            assert r['stdout']=='False\n' and r['sandbox_id']!=first
            p=await warm();assert p['occupied']==2 and p['total']==4,p
            queued=asyncio.create_task(execute(u,'echo queued',backend='sandbox'))
            for _ in range(50):
                if (await status(u))['state']=='queued':break
                await asyncio.sleep(.1)
            else:raise AssertionError('No queued state')
            assert not queued.done()
            await c.post('/sessions/'+t+'/cancel')
            r=await queued;assert r['stdout']=='queued\n'
            hanging=asyncio.create_task(execute(s,"python -c \"import os,time;os.setsid();time.sleep(90)\" & wait",backend='sandbox'))
            await asyncio.sleep(1)
            await c.post('/sessions/'+s+'/cancel')
            try:await hanging;raise AssertionError('Cancellation not observed')
            except httpx.HTTPStatusError as e:assert e.response.status_code==409
            saved=(await c.get('/sessions/'+s+'/checkpoint')).json()
            assert saved==state[s]
            await c.post('/sessions/'+u+'/cancel')
            r=await execute(s,"python -c \"from pathlib import Path; print(Path('node.txt').read_text())\"")
            assert r['sandbox_id']!=first and r['stdout']=='node-ok\n'
            isolated=await c.get('/sessions/'+s+'/checkpoint',headers={'Authorization':'Bearer '+(tokens.get('codex') or tokens['lane-1'])})
            assert isolated.json()=={'version':0,'files':{}}
            print('PASS virtual output, rollback/fallback once, Python/Node, readonly, timeout, 2+2 pool, queue, cancellation, checkpoint recovery, lane isolation',flush=True)
        finally:
            for s in sessions:await c.post('/sessions/'+s+'/cancel')
            await warm()
    # Remove only this invocation's test checkpoints, after all executions stopped.
    import sqlite3
    with sqlite3.connect('/data/execution.sqlite3') as db:
        for s in sessions:db.execute('DELETE FROM checkpoints WHERE key=?',('main/'+s,))
asyncio.run(main())
