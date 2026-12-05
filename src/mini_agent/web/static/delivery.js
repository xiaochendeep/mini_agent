/* Session-scoped output/source ledger. No model-generated evidence. */
let deliveryAll=false,deliveryCategory='source',deliveryFilter='all';
function deliveryURL(ref){
  if(ref.kind==='workspace')return `/api/sessions/${state.activeSessionId}/workspace-file?path=${encodeURIComponent(ref.location)}`;
  if(ref.location.startsWith('/api/'))return ref.location;
  try{const u=new URL(ref.location);return ['http:','https:'].includes(u.protocol)?u.href:'#';}catch{return '#';}
}
async function refreshDelivery(){
  const body=document.querySelector('#delivery-content');
  if(!body||document.querySelector('#delivery-panel').classList.contains('hidden'))return;
  if(!state.activeSessionId){body.innerHTML='<p class="hint">开始会话后，输出内容和来源会显示在这里。</p>';return;}
  const sid=state.activeSessionId;
  try{
    const [refs,status]=await Promise.all([api(`/api/sessions/${sid}/references`),api(`/api/sessions/${sid}/sandbox`)]);
    if(sid!==state.activeSessionId)return;
    const labels={queued:'等待沙箱',running:'执行中',leased:'会话沙箱就绪',virtual:'仿真 Shell 就绪',unavailable:'执行服务不可用',not_configured:'尚未配置执行服务'};
    let html=`<div class="delivery-runtime">${escHtml(labels[status.state]||status.state)} · 预热 ${status.warm_ready||0}/2 · 占用 ${status.occupied||0}/2</div>`;
    if(deliveryAll)html+=`<label>类型 <select id="delivery-filter"><option value="all">全部</option><option value="file">文件</option><option value="url">链接</option><option value="workspace">代码来源</option></select></label>`;
    for(const category of ['output','source']){
      const group=refs.filter(r=>r.category===category&&(deliveryFilter==='all'||r.kind===deliveryFilter));
      html+=`<section class="delivery-group"><header><h3>${category==='output'?'输出内容':'来源'}</h3><button type="button" data-delivery-add="${category}" aria-label="添加${category==='output'?'输出':'来源'}">＋</button></header>`;
      for(const ref of group.slice(0,deliveryAll?group.length:4)){
        html+=`<div class="delivery-row"><span>${ref.kind==='url'?'◎':ref.kind==='workspace'?'⌘':'▤'}</span><div><a href="${escHtml(deliveryURL(ref))}" target="_blank" rel="noopener noreferrer">${escHtml(ref.title)}</a><small>${ref.provenance==='user'?'用户添加，未验证':ref.provenance==='tool'?'工具记录':'系统记录'}${ref.status==='incomplete'?' · 未完成':''}</small>${ref.run?`<button class="delivery-origin" type="button" data-delivery-run="${escHtml(ref.run)}">查看对应任务</button>`:''}</div><button type="button" data-delivery-hide="${escHtml(ref.id)}" title="从列表移除，不删除文件">×</button></div>`;
      }
      if(!group.length)html+='<p class="hint">暂无记录</p>';
      html+='</section>';
    }
    html+=`<button type="button" id="delivery-show-all">${deliveryAll?'收起':'查看全部'}</button>`;
    body.innerHTML=html;
    body.querySelectorAll('[data-delivery-add]').forEach(b=>b.onclick=()=>{deliveryCategory=b.dataset.deliveryAdd;document.querySelector('#delivery-add-form').classList.remove('hidden');});
    body.querySelectorAll('[data-delivery-hide]').forEach(b=>b.onclick=async()=>{await api(`/api/sessions/${sid}/references/${b.dataset.deliveryHide}`,{method:'DELETE'});await refreshDelivery();});
    body.querySelectorAll('[data-delivery-run]').forEach(b=>b.onclick=()=>{document.querySelector(`[data-run-id="${b.dataset.deliveryRun}"]`)?.scrollIntoView({behavior:'smooth',block:'start'});});
    document.querySelector('#delivery-show-all').onclick=()=>{deliveryAll=!deliveryAll;deliveryFilter='all';refreshDelivery();};
    const filter=document.querySelector('#delivery-filter');if(filter){filter.value=deliveryFilter;filter.onchange=()=>{deliveryFilter=filter.value;refreshDelivery();};}
  }catch(error){body.textContent=`加载失败：${error.message}`;}
}
document.querySelector('#btn-delivery').onclick=()=>{document.querySelector('#delivery-panel').classList.toggle('hidden');refreshDelivery();};
document.querySelector('#delivery-close').onclick=()=>document.querySelector('#delivery-panel').classList.add('hidden');
document.querySelector('#delivery-add-cancel').onclick=()=>document.querySelector('#delivery-add-form').classList.add('hidden');
document.querySelector('#delivery-add-form').onsubmit=async event=>{
  event.preventDefault();if(!state.activeSessionId)await createNewSession();
  const sid=state.activeSessionId,files=document.querySelector('#delivery-add-file').files,url=document.querySelector('#delivery-add-url').value.trim();
  try{
    if(url)await api(`/api/sessions/${sid}/references`,{method:'POST',body:JSON.stringify({category:deliveryCategory,url,title:document.querySelector('#delivery-add-title').value.trim()})});
    for(const file of files){const fd=new FormData();fd.append('file',file);await api(`/api/sessions/${sid}/files?category=${deliveryCategory}`,{method:'POST',body:fd});}
    event.target.reset();event.target.classList.add('hidden');await refreshDelivery();
  }catch(error){alert(error.message);}
};
setInterval(refreshDelivery,3000);
