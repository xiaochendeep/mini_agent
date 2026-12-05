// Creates only test-owned sessions/memories; never changes runtime configuration.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {setTimeout as delay} from 'node:timers/promises';
const lanes = process.argv.slice(2).length ? process.argv.slice(2) : ['codex','antigravity','hermes','deepseekharness','cursor','main'];
const ports = {'codex':8781,'antigravity':8782,'hermes':8783,main:8784,deepseekharness:8785,cursor:8786};
for (const lane of lanes) {
  const port=ports[lane]; assert(port, 'Unknown lane');
  const call = async (path, method='GET', body) => {
    const res=await fetch(`http://127.0.0.1:${port}${path}`, {method, headers:{'Content-Type':'application/json',Connection:'close'}, body: body === undefined ? undefined : JSON.stringify(body), signal:AbortSignal.timeout(15000)});
    assert(res.ok, `${lane}: ${method} ${path}: ${res.status}`); return res.json();
  };
  const wait = async id => {
    for(let i=0;i<150;i++){const r=await call(`/api/runs/${id}`);if(r.ended_at)return r;await delay(100)}
    throw Error('Run did not settle');
  };
  let sid,mid;
  try {
    const cfg=await call('/api/config');
    sid=(await call('/api/sessions','POST',{title:`foundation-smoke-${Date.now()}`})).session_id;
    mid=(await call('/api/memory/long-term','POST',{content:`foundation-smoke-${sid}`})).id;
    if(cfg.provider_mode==='mock'){
      const body={message:'hello foundation',request_id:'same-request'};
      const first=await call(`/api/sessions/${sid}/runs`,'POST',body);
      const duplicate=await call(`/api/sessions/${sid}/runs`,'POST',body);
      assert.equal(first.id,duplicate.id);
      const second=await call(`/api/sessions/${sid}/runs`,'POST',{message:'hello again',request_id:'next-request'});
      assert.equal((await wait(first.id)).status,'completed');
      assert.equal((await wait(second.id)).status,'completed');
      assert.equal((await call(`/api/sessions/${sid}`)).runs.length,2);
      const res=await fetch(`http://127.0.0.1:${port}/api/runs/${first.id}/events`,{signal:AbortSignal.timeout(15000)});
      const text=await res.text(); assert(text.includes('event: run_start') && text.includes('event: task_end'));
      if(cfg.approval_mode==='ask'){
        const pending=await call(`/api/sessions/${sid}/runs`,'POST',{message:'生成一份 Word 验证报告',request_id:'cancel-write'});
        let approval;
        for(let i=0;i<100;i++){
          approval=(await call('/api/approvals')).find(x=>x.task_id===pending.id);
          if(approval)break;await delay(100);
        }
        assert(approval,'Expected write approval');
        await call(`/api/runs/${pending.id}/cancel`,'POST');
        assert.equal((await wait(pending.id)).status,'cancelled');
        assert(!(await call('/api/approvals')).some(x=>x.task_id===pending.id));
      }
    }
    for(const [other,p] of Object.entries(ports)){
      if(other===lane)continue;
      const res=await fetch(`http://127.0.0.1:${p}/api/sessions`,{signal:AbortSignal.timeout(15000)});
      assert(!(await res.json()).some(s=>s.session_id===sid),'Cross-lane session leak');
    }
    execFileSync('kubectl',['--context','kind-mini-agent','-n','mini-agent','rollout','restart',`deployment/${lane}`],{stdio:'inherit'});
    execFileSync('kubectl',['--context','kind-mini-agent','-n','mini-agent','rollout','status',`deployment/${lane}`,'--timeout=180s'],{stdio:'inherit'});
    let recovered;
    for(let i=0;i<30;i++){try{recovered=await call(`/api/sessions/${sid}`);break}catch{await delay(500)}}
    assert.equal(recovered.session_id,sid);
    assert((await call('/api/memory/long-term')).some(m=>m.id===mid));
    console.log(`${lane}: admission, replay, cancellation, isolation and restart persistence PASS`);
  } finally {
    if(sid){
      for(const r of await call(`/api/sessions/${sid}/runs`)){if(!r.ended_at){await call(`/api/runs/${r.id}/cancel`,'POST');await wait(r.id)}}
      await call(`/api/sessions/${sid}`,'DELETE');
    }
    if(mid)await call(`/api/memory/long-term/${mid}`,'DELETE');
  }
}
