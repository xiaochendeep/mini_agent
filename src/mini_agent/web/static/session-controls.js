/* Both controls consume server state; no inferred approval or token counts. */
let controlSid=null, controlModel=null, controlPermission=null, controlContext=null, controlBusy=false, controlFresh=0;
const permissionLabels={inherit:'继承默认',readonly:'只读',confirm:'写入需确认',sandbox_auto:'沙箱内自动'};
function capacityLabel(source=''){
  if(source.startsWith('gateway_cached'))return '网关缓存'+(source.includes('custom_capped')?'（已应用自定义上限）':'');
  if(source.startsWith('gateway'))return '网关当前容量'+(source.includes('custom_capped')?'（已应用自定义上限）':'');
  return {custom:'用户配置',catalog_fallback:'模型目录默认值（未验证）',legacy:'历史记录（未验证）'}[source]||source;
}
function contextSummary(){
  const c=controlContext;
  if(!c)return '上下文数据暂不可用';
  if(c.ratio==null)return '上下文尚未统计';
  return `${c.measurement==='actual'?'实际':'估算'} ${Number(c.input_tokens).toLocaleString()} / ${Number(c.context_window).toLocaleString()} · ${Math.round(c.ratio*100)}%${c.stale?' · 旧数据':''}`;
}
function renderControls(){
  const p=controlPermission,button=$('#btn-composer-permission');
  button.textContent=p ? `${permissionLabels[p.mode]}${p.pending_count?' · 待确认 '+p.pending_count:''}` : '权限未加载';
  if(p?.readonly&&p.mode!=='readonly')button.textContent+=' · 只读限制';
  const c=controlContext,ratio=c?.ratio,ring=$('#composer-activity'),pill=$('#ctx-meter-pill');
  const pct=ratio==null?null:Math.round(ratio*100),threshold=state.config?.compact_threshold_ratio??.8;
  ring.style.setProperty('--context-fill',`${Math.max(0,Math.min(100,pct??0))}%`);
  ring.classList.toggle('context-warn',ratio!=null&&ratio>=threshold-.1);
  ring.classList.toggle('context-full',ratio!=null&&ratio>=threshold);
  ring.title=contextSummary();ring.setAttribute('aria-label',contextSummary());
  pill.textContent=pct==null?'Ctx —':`Ctx ${pct}%${c.stale?'*':''}`;pill.title=contextSummary();
  pill.classList.toggle('warn',ratio!=null&&ratio>=threshold-.1);
}
async function refreshSessionControls(force=false){
  const sid=state.activeSessionId,model=state.config?.provider_mode==='mock'?'gemini-demo-mock':state.config?.model;
  if(sid!==controlSid||model!==controlModel){controlSid=sid;controlModel=model;controlContext=null;controlPermission=null;controlFresh=0;renderControls();}
  if(!sid||controlBusy||(!force&&Date.now()-controlFresh<1000))return;
  controlBusy=true;
  try{
    const [p,c]=await Promise.all([api(`/api/sessions/${sid}/permissions`),api(`/api/sessions/${sid}/context`)]);
    if(sid!==state.activeSessionId||model!==controlModel)return;
    controlPermission=p;
    if(!controlContext?.timestamp||(c.timestamp&&c.timestamp>=controlContext.timestamp))controlContext=c;
    controlFresh=Date.now();renderControls();
    if(state.activeSession)renderInspector();
  }catch{if(sid===controlSid){controlPermission=null;if(controlContext)controlContext={...controlContext,stale:true};renderControls();}}
  finally{controlBusy=false;}
}
function receiveContextUsage(sid,data){
  if(sid!==state.activeSessionId||data.model!==controlModel)return;
  controlContext=data;renderControls();
}
function controlDialog(title){
  document.querySelector('#session-control-dialog')?.remove();
  const dialog=document.createElement('dialog');dialog.id='session-control-dialog';
  dialog.innerHTML=`<header><h3>${escHtml(title)}</h3><button type="button" aria-label="关闭">×</button></header><div class="control-body"></div>`;
  dialog.querySelector('button').onclick=()=>dialog.close();dialog.addEventListener('close',()=>dialog.remove());
  document.body.append(dialog);dialog.showModal();return dialog;
}
let permissionPopover=null;
function permissionError(error){
  try{const parsed=JSON.parse(error.message);if(typeof parsed.detail==='string')return parsed.detail;}catch{}
  return error.message||'请求失败，请稍后重试。';
}
async function openSessionPermissions(){
  if(permissionPopover){permissionPopover.close();return;}
  const anchor=$('#btn-composer-permission'),panel=document.createElement('section');
  panel.id='session-permission-popover';panel.setAttribute('role','dialog');panel.setAttribute('aria-labelledby','permission-popover-title');
  panel.innerHTML='<header><span id="permission-popover-title">如何批准 Mini Agent 操作？</span><button type="button" class="permission-help" aria-expanded="false">了解更多</button></header><p class="permission-explanation" hidden>设置仅影响当前会话，并受泳道的文件、网络和执行限制约束。沙箱内自动不会免除原仓库回写及外部修改的确认。</p><div class="permission-body" aria-live="polite">正在加载权限…</div>';
  document.body.append(panel);anchor.setAttribute('aria-expanded','true');anchor.setAttribute('aria-controls',panel.id);anchor.setAttribute('aria-haspopup','dialog');
  const events=new AbortController(),body=panel.querySelector('.permission-body');
  function position(){
    const r=anchor.getBoundingClientRect(),v=window.visualViewport,left=v?.offsetLeft||0,top=v?.offsetTop||0,w=v?.width||innerWidth,h=v?.height||innerHeight;
    panel.style.maxWidth=`${w-24}px`;panel.style.maxHeight=`${h-24}px`;
    const height=panel.offsetHeight,above=r.top-top-10,below=top+h-r.bottom-10;
    const useAbove=above>=height||above>=below;
    panel.style.maxHeight=`${Math.max(80,useAbove?above-12:below-12)}px`;
    panel.style.left=`${Math.max(left+12,Math.min(r.left,left+w-panel.offsetWidth-12))}px`;
    panel.style.top=`${Math.max(top+12,useAbove?r.top-panel.offsetHeight-10:r.bottom+10)}px`;
  }
  function close(){events.abort();observer.disconnect();panel.remove();if(permissionPopover?.panel===panel)permissionPopover=null;anchor.setAttribute('aria-expanded','false');anchor.focus({preventScroll:true});}
  permissionPopover={panel,close};
  const observer=new ResizeObserver(position);observer.observe(panel);observer.observe(anchor);
  const options={signal:events.signal};
  document.addEventListener('pointerdown',e=>{if(!panel.contains(e.target)&&!anchor.contains(e.target))close();},options);
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){e.preventDefault();close();}},options);
  panel.addEventListener('keydown',e=>{
    if(!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return;
    const choices=[...panel.querySelectorAll('.permission-option:not(:disabled)')];if(!choices.length)return;
    e.preventDefault();const i=choices.indexOf(document.activeElement);
    choices[e.key==='Home'?0:e.key==='End'?choices.length-1:(i+(e.key==='ArrowUp'?-1:1)+choices.length)%choices.length].focus();
  },options);
  panel.addEventListener('focusout',e=>{if(e.relatedTarget&&!panel.contains(e.relatedTarget)&&e.relatedTarget!==anchor)close();},options);
  window.addEventListener('resize',position,options);window.addEventListener('scroll',position,{...options,capture:true});
  window.visualViewport?.addEventListener('resize',position,options);window.visualViewport?.addEventListener('scroll',position,options);
  panel.querySelector('.permission-help').onclick=e=>{const text=panel.querySelector('.permission-explanation');text.hidden=!text.hidden;e.target.setAttribute('aria-expanded',String(!text.hidden));position();};
  position();panel.querySelector('.permission-help').focus({preventScroll:true});
  let sid,p;
  try{
    if(!state.activeSessionId)await createNewSession();
    sid=state.activeSessionId;p=await api(`/api/sessions/${sid}/permissions`);
    if(!panel.isConnected)return;
    if(sid!==state.activeSessionId){close();return;}
    controlPermission=p;renderControls();
  }catch(e){if(panel.isConnected)body.textContent=`无法加载权限：${permissionError(e)}`;return;}
  body.textContent='';
  const descriptions={inherit:`沿用泳道默认策略：${({ask:"需要确认",auto:"自动放行",deny:"拒绝修改"})[p.approval_mode]}，${p.approval_min_risk==="destructive"?"仅破坏性操作":"写入及破坏性操作"}`,readonly:'只读文件；禁止写入、命令执行和外部修改',confirm:'工作区写入和命令执行前确认；回写及外部修改也确认',sandbox_auto:'工作区及沙箱内自动执行；原仓库回写、远程和跨会话修改仍确认'};
  const icons={readonly:'<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',confirm:'<path d="M8 12V5a2 2 0 0 1 4 0v6-8a2 2 0 0 1 4 0v8-5a2 2 0 0 1 4 0v9c0 4-3 7-7 7h-1c-2 0-4-1-5-3l-4-6a2 2 0 0 1 3-2l2 2Z"/>',sandbox_auto:'<path d="m12 2 9 4v6c0 5-9 10-9 10S3 17 3 12V6Z"/><path d="m8 12 3 3 5-6"/>',inherit:'<path d="M4 7h16M4 17h16"/><circle cx="9" cy="7" r="3"/><circle cx="15" cy="17" r="3"/>'};
  for(const mode of ['readonly','confirm','sandbox_auto','inherit']){
    const b=document.createElement('button');b.type='button';b.className='permission-option'+(mode==='inherit'?' permission-inherit':'');b.disabled=p.locked;b.setAttribute('aria-pressed',String(p.mode===mode));
    b.innerHTML=`<svg class="permission-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[mode]}</svg><span><strong>${permissionLabels[mode]}</strong><small>${escHtml(descriptions[mode])}</small></span><span class="permission-check" aria-hidden="true">${p.mode===mode?'✓':''}</span>`;
    b.onclick=async()=>{
      if(sid!==state.activeSessionId){close();return;}
      const choices=body.querySelectorAll('.permission-option');choices.forEach(x=>x.disabled=true);
      try{const saved=await api(`/api/sessions/${sid}/permissions`,{method:'PUT',body:JSON.stringify({mode})});if(sid===state.activeSessionId){controlPermission=saved;renderControls();}if(panel.isConnected)close();await refreshSessionControls(true);}
      catch(e){if(panel.isConnected){body.querySelector('.control-error').textContent=permissionError(e);choices.forEach(x=>x.disabled=p.locked);b.focus();}}
    };body.append(b);
  }
  const note=document.createElement('p');note.textContent=[p.locked?'请先结束当前会话中的任务，再切换权限。':'仅影响当前会话。',...p.limits].join(' ');body.append(note);
  const error=document.createElement('p');error.className='control-error';error.setAttribute('role','alert');body.append(error);
  if(p.pending_count){const b=document.createElement('button');b.className='permission-pending';b.textContent=`查看 ${p.pending_count} 项待确认操作`;b.onclick=async()=>{try{const approvals=await api('/api/approvals');if(sid!==state.activeSessionId)return;if(panel.isConnected)close();for(const r of approvals)if(r.session_id===sid)renderApprovalCard(r);}catch(e){error.textContent=permissionError(e);}};body.append(b);}
  position();(body.querySelector('.permission-option[aria-pressed="true"]:not(:disabled)')||panel.querySelector('.permission-help')).focus({preventScroll:true});
}
$('#composer-activity').onclick=async()=>{
  await refreshSessionControls(true);const d=controlDialog('最近请求的上下文'),c=controlContext;
  d.querySelector('.control-body').textContent=contextSummary()+(c?`\n模型：${c.model}\n容量来源：${capacityLabel(c.capacity_source)}\n统计时间：${c.timestamp?new Date(c.timestamp).toLocaleString():'尚无请求'}\n自动压缩阈值：${Math.round((state.config?.compact_threshold_ratio??.8)*100)}%\n不包含尚未发送的草稿，不累计历史请求用量。`:'');
};
setInterval(refreshSessionControls,3000);
refreshSessionControls();

$('.mobile-history-btn').onclick=()=>$('#sidebar').classList.toggle('mobile-open');
const controlNarrow=matchMedia('(max-width:980px)');
function collapseNarrowInspector(){if(controlNarrow.matches)$('#inspector-drawer').classList.add('collapsed');}
controlNarrow.addEventListener('change',collapseNarrowInspector);collapseNarrowInspector();
