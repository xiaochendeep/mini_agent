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
async function openSessionPermissions(){
  if(!state.activeSessionId)await createNewSession();
  await refreshSessionControls(true);
  const sid=state.activeSessionId,p=controlPermission,dialog=controlDialog('当前会话权限'),body=dialog.querySelector('.control-body');
  if(!p){body.textContent='无法加载权限，请稍后重试。';return;}
  const descriptions={inherit:`沿用泳道默认策略：${({ask:"需要确认",auto:"自动放行",deny:"拒绝修改"})[p.approval_mode]}，${p.approval_min_risk==="destructive"?"仅破坏性操作":"写入及破坏性操作"}`,readonly:'只读文件；禁止写入、命令执行和外部修改',confirm:'工作区写入和命令执行前确认；回写及外部修改也确认',sandbox_auto:'工作区及沙箱内自动执行；原仓库回写、远程和跨会话修改仍确认'};
  for(const mode of ['inherit','readonly','confirm','sandbox_auto']){
    const b=document.createElement('button');b.className='permission-option';b.disabled=p.locked;
    b.innerHTML=`<strong>${p.mode===mode?'✓ ':''}${permissionLabels[mode]}</strong><small>${escHtml(descriptions[mode])}</small>`;
    b.onclick=async()=>{b.disabled=true;try{await api(`/api/sessions/${sid}/permissions`,{method:'PUT',body:JSON.stringify({mode})});dialog.close();await refreshSessionControls(true);}catch(e){body.querySelector('.control-error').textContent=e.message;b.disabled=false;}};body.append(b);
  }
  const note=document.createElement('p');note.textContent=[p.locked?'请先结束当前会话中的任务，再切换权限。':'仅影响当前会话。',...p.limits].join(' ');body.append(note);
  const error=document.createElement('p');error.className='control-error';body.append(error);
  if(p.pending_count){const b=document.createElement('button');b.textContent=`查看 ${p.pending_count} 项待确认操作`;b.onclick=async()=>{dialog.close();for(const r of await api('/api/approvals'))if(r.session_id===sid)renderApprovalCard(r);};body.append(b);}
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
