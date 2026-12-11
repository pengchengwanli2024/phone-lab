window.CommerceLivePlans=({api,repaint,toast})=>{
  const ui=window.CommerceUI,esc=ui.escape;
  const clock=value=>{if(!value)return '时间未记录';const date=new Date(value);return Number.isNaN(date.getTime())?'时间未记录':date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})};
  const state={readiness:null,data:null,key:'',input:{},saving:false,pending:null,basis:null,loadVersion:0};
  const fields={sold_units:'窗口内销量（件）',window_days:'销量观察天数',lead_time_days:'补货到货天数',safety_days:'安全库存天数',pack_size:'每箱件数',inbound_units:'确认在途数量（没有请填 0）',inbound_due_at:'在途预计到达时间（带时区）',source_ref:'销量来源文件、行号或后台位置',demand_observed_at:'销量资料实际核对时间（带时区）'};
  const deliveryLabels={pending:'待发送',sending:'发送中',unknown:'结果不明，先核对群内',sent:'接口确认接收',failed:'失败或旧提醒已停止'};
  const labels={stock_row_not_found:'该商品与履约范围已不存在，请重新选择。',future_demand_observation:'销量核对时间不能是未来时间。',invalid_observation_time:'请填写带时区的有效时间，例如使用下方的当前核对时间。',idempotency_conflict:'同一提交标识的内容发生变化，请刷新后重试。'};
  const button=(label,action,attrs={})=>ui.button({label,attrs:{'data-live-action':action,...attrs,disabled:state.saving}});
  async function desktopReadiness(){try{return await api('commerce_live_readiness',{scope:'desktop'});}catch(error){if(error.message!=='invalid_arguments')throw error;const r=await api('commerce_live_readiness'),deferred=r.checks.filter(c=>['feishu','test','receipt','notifications'].includes(c.key)),checks=r.checks.filter(c=>!deferred.includes(c));return {...r,scope:'desktop',checks,deferred,total:checks.length,complete:checks.filter(c=>c.status==='ready').length,notice:'桌面经营核验；手机通知后置。'};}}
  async function load(){
    const version=++state.loadVersion;
    const [readiness,data]=await Promise.all([desktopReadiness(),api('commerce_live_restock_list')]);
    if(version!==state.loadVersion)return;
    if(state.data?.scope_sha256!==data.scope_sha256)Object.assign(state,{key:'',input:{},pending:null,basis:null});
    Object.assign(state,{readiness,data});
  }
  const basisChanged=()=>Boolean(state.data?.basis_sha256&&state.basis!==state.data.basis_sha256);
  function adoptBasis(){state.basis=state.data?.basis_sha256;state.pending=null;}
  function sourceNav(){return ui.restockSources?.('live')||'';}
  function readiness(){const r=state.readiness;if(!r)return '';return `<details class="live-plan-readiness"><summary>快照与口径准备 · ${r.complete}/${r.total} 项就绪</summary>${ui.table(['检查项','状态','下一步'],r.checks.map(c=>`<tr><td>${esc(c.label)}</td><td>${ui.badge(c.status==='ready'?'已完成':'待处理',c.status==='ready'?'success':'warning')}</td><td>${c.status==='ready'?esc(c.detail):`${esc(c.detail)} ${button(c.action==='sync'?'同步一次':'打开接入向导',c.action==='sync'?'sync':'setup')}`}</td></tr>`))+`<p class="muted">${esc(r.notice)}</p><details><summary>手机与通知（后置）</summary><h3>最近通知回执</h3>`+ui.table(['状态','更新于','回执代码'],r.deliveries.map(d=>`<tr><td>${esc(deliveryLabels[d.status]||d.status)}</td><td>${esc(clock(d.updated_at))}</td><td><code>${esc(d.code||'尚无回执')}</code></td></tr>`),'尚无通知记录；桌面首发不要求开启手机通知。')+'</details>'}</details>`;}
  function render(){
    if(!state.data)return '';
    const rows=state.data.candidates,row=rows.find(r=>r.key===state.key);
    const changed=basisChanged(),scope=state.data;
    const review=changed?`<p role="status">订单或库存依据已更新，输入已保留。</p>${button('使用当前依据','plan-rebind')}`:'';
    const form=rows.length?`${ui.field('商品与履约范围（按产品 ID 区分）',ui.select({id:'live-plan-row',value:state.key,disabled:state.saving,options:[{value:'',label:'请选择一条真实库存记录'},...rows.map(r=>({value:r.key,label:`${r.offer_id||r.sku||r.product_id} · ${r.type} · 产品 ${r.product_id}`}))]}))}${row?`<p>可售库存 <strong>${row.available??'未知'}</strong> · ${esc(row.type)} · ${esc(row.scope)}。</p><p class="muted">快照读取于 ${esc(clock(row.observed_at))} · ${row.fresh?'有效期内':'已过期，需重新同步'}</p>${scope.basis_sha256?`<p class="muted">订单范围 ${scope.orders_observed_at&&!scope.orders_fresh?'已过期':scope.orders_scope_confirmed?'已确认':'待核对'} · ${esc(clock(scope.orders_observed_at))}。可售口径 ${({present_is_available:'present',present_minus_reserved:'present − reserved'})[scope.stock_basis]||'待核对'}。</p>`:''}${review}<details class="live-plan-evidence"><summary>库存原始字段与来源</summary><p>在库 present：${row.present}；预留 reserved：${row.reserved}。</p><p class="muted">原始时间：${esc(row.observed_at)}<br>库存快照 SHA-256：${esc(row.source_sha256)}</p></details><form id="live-restock-form" novalidate><div class="live-plan-input-grid">${[['销量、交期与整箱',['sold_units','window_days','lead_time_days','safety_days','pack_size']],['在途与来源依据',['inbound_units','inbound_due_at','source_ref','demand_observed_at']]].map(([label,keys])=>`<fieldset><legend>${label}</legend><div class="analysis-fields">${keys.map(key=>ui.field(fields[key],ui.input({id:'live-plan-'+key,'data-live-plan-field':key,type:['inbound_due_at','source_ref','demand_observed_at'].includes(key)?'text':'number',value:state.input[key]??'',min:['window_days','pack_size'].includes(key)?1:0,step:1,maxlength:1000,disabled:state.saving}))).join('')}</div></fieldset>`).join('')}</div><div class="form-actions">${ui.button({label:state.saving?'正在保存…':'保存补货草稿',variant:'primary',attrs:{type:'submit',disabled:state.saving||changed&&!state.pending}})}${button('使用当前核对时间','plan-now')}</div></form>`:''}`:ui.empty('先完成一次库存只读同步，再选择实际商品与履约范围。');
    const plans=state.data.plans.map(p=>{const r=p.current_result;const missing=(r.missing||[]).map(k=>({available:'已核对可售库存',...fields})[k]||k);const reason=[...p.reason_zh,...missing.map(k=>'待补充：'+k),r.reason==='inbound_unknown'?'请明确在途数量与预计到达时间':'',r.reason==='no_demand_observed'?'观察期内销量为零，暂不推断采购量':''].filter(Boolean);return `<article class="ops-alert"><strong>${esc(p.stock.offer_id||p.stock.sku||p.stock.product_id)} · ${esc(p.stock.type)}</strong> ${ui.badge(r.status==='CALCULATED'?'待复核草稿':'资料不足或已失效',r.status==='CALCULATED'?'blue':'warning')}<p>${r.status==='CALCULATED'?`整箱建议 ${r.suggested_qty} 件；日均 ${r.velocity} 件；覆盖 ${r.days_of_cover} 天；可扣减在途 ${r.eligible_inbound} 件。`:'当前补货数量保持未知。'}${reason.map(esc).join('；')}</p><p class="muted">库存读取于 ${esc(clock(p.stock.observed_at))} · ${esc(p.scope)}</p><details><summary>查看历史测算和来源</summary><p class="muted">${p.result?.suggested_qty!=null?`历史整箱建议 ${esc(p.result.suggested_qty)} 件<br>`:''}订单来源：${esc(p.orders_snapshot?.observed_at||'未绑定')}<br>销量来源：${esc(p.input.source_ref||'待填写')}<br>销量核对时间：${esc(p.input.demand_observed_at||'待填写')}<br>库存来源：${esc(p.stock.observed_at)}<br>库存 SHA-256：${esc(p.snapshot_sha256)}<br>${esc(p.scope)}。按输入窗口外推；在途扣减需满足预计到达条件；草稿不执行采购。</p></details>${button('载入为新草稿','plan-load',{'data-plan-id':p.id})} ${button('导出草稿与证据','plan-export',{'data-plan-id':p.id})}</article>`}).join('');
    return `<section class="live-planning-workspace">${sourceNav()}${ui.card({title:'平台快照补货',attrs:{id:'live-planning'},content:`<p class="muted">库存来自所选商品与履约范围快照；销量、交期和在途须人工核对。缺项、口径未确认或来源过期时数量保持未知，销量资料须在24小时内核对。</p>${form}`})}${readiness()}${ui.card({title:'已保存补货草稿',content:plans||ui.empty('尚未保存草稿。保存后可跨客户端查看，并导出中文字段说明和来源证据。')})}</section>`;
  }
  document.addEventListener('input',event=>{const key=event.target.dataset.livePlanField;if(!key)return;state.input[key]=event.target.value;state.pending=null});
  document.addEventListener('change',event=>{if(event.target.id==='live-plan-row'){state.key=event.target.value;state.input={};adoptBasis();repaint()}});
  async function save(){
    if(state.saving||basisChanged()&&!state.pending)return;const row=state.data?.candidates.find(r=>r.key===state.key);if(!row)return;
    const input={};for(const [key,value]of Object.entries(state.input)){if(value==='')continue;input[key]=['inbound_due_at','source_ref','demand_observed_at'].includes(key)?value:Number(value)}
    const frozen=state.pending?.frozen||{row_key:row.key,source_sha256:row.source_sha256,input,...(state.basis?{expected_basis_sha256:state.basis}:{})};
    if(!state.pending)state.pending={frozen,key:crypto.randomUUID()};
    state.saving=true;repaint();
    let focusReview=false;
    try{await api('commerce_live_restock_save',{...frozen,idempotency_key:state.pending.key});await load();toast('补货草稿已保存，来源证据已绑定。')}
    catch(e){
      if(['restock_basis_changed_refresh_first','stock_source_changed_refresh_first'].includes(e.message)){
        state.pending=null;
        const scope=state.data?.scope_sha256;
        try{
          await load();focusReview=true;
          if(scope!==state.data?.scope_sha256)toast('店铺已切换，请重新选择商品。');
          else if(!state.data.candidates.some(r=>r.key===state.key))toast('商品与履约范围已变化，请重新选择。');
        }catch{toast('依据已变化，请刷新后核对。')}
        return;
      }
      toast(labels[e.message]||(e.message.startsWith('invalid_')&&fields[e.message.slice(8)]?'请核对“'+fields[e.message.slice(8)]+'”：填写有效范围内的整数。':'未能保存：'+e.message));
    }
    finally{
      state.saving=false;repaint();
      if(focusReview)(document.querySelector('[data-live-action="plan-rebind"]')||document.getElementById('live-plan-row'))?.focus();
    }
  }
  document.addEventListener('submit',e=>{if(e.target.id!=='live-restock-form')return;e.preventDefault();save()});
  document.addEventListener('keydown',e=>{if(e.isComposing||e.keyCode===229)return;if(e.key==='Enter'&&e.target.form?.id==='live-restock-form'){e.preventDefault();save()}});
  document.addEventListener('click',e=>{const b=e.target.closest('button');if(b?.type==='submit'&&b.form?.id==='live-restock-form'){e.preventDefault();e.stopImmediatePropagation();save()}});
  async function action(name,b){if(name==='plan-rebind'){adoptBasis();repaint();document.querySelector('#live-restock-form button[type=submit]')?.focus();return true}if(name==='plan-load'){const p=state.data.plans.find(p=>p.id===b.dataset.planId);if(!p||!state.data.candidates.some(r=>r.key===p.stock.key)){toast('该产品与履约范围已不在当前库存中，请先同步核对。');return true}state.key=p.stock.key;state.input=Object.fromEntries(Object.entries(p.input).map(([k,v])=>[k,v==null?'':String(v)]));adoptBasis();repaint();toast('已载入原输入，请核对当前库存和资料时间后另存草稿。');return true}if(name==='plan-now'){state.input.demand_observed_at=new Date().toISOString();state.pending=null;repaint();return true}if(name==='plan-export'){const r=await api('commerce_live_restock_export',{plan_id:b.dataset.planId});const u=URL.createObjectURL(new Blob([r.content],{type:'application/json;charset=utf-8'}));const a=document.createElement('a');a.href=u;a.download=r.filename;a.click();setTimeout(()=>URL.revokeObjectURL(u),2000);return true}return false}
  function select(key){if(!state.data?.candidates.some(r=>r.key===key)){toast('该库存范围已变化，请刷新后重新选择。');return}if(state.key!==key){state.key=key;state.input={};adoptBasis()}repaint();document.querySelector('#live-planning')?.scrollIntoView({block:'start'})}
  return {load,render,action,select,isEditing:()=>state.saving||!!document.activeElement?.closest('#live-restock-form,#live-plan-row,[data-live-action=plan-rebind]')};
};
