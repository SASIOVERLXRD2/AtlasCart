function detailFields(fields) {
  return `<dl class="detail-fields">${fields.map(([label,value])=>`<dt>${t(label)}</dt><dd data-user-content>${escapeHtml(value??t('尚未处理'))}</dd>`).join('')}</dl>`;
}
function detailDate(value) {
  return value?new Date(value).toLocaleString({zh:'zh-CN',en:'en-US',ja:'ja-JP'}[state.lang]):null;
}
function showRecordDetail(title,content,recordId='') {
  $('#modal').classList.remove('hidden');
  $('#modal-content').innerHTML=`<h2 ${recordId?'id="'+recordId+'"':''}>${t(title)}</h2>${content}<div class="form-actions"><button class="outline-btn" id="record-close">${t('关闭')}</button></div>`;
  const opener=document.activeElement,close=$('#record-close');
  close.onclick=()=>{$('#modal').classList.add('hidden');opener?.focus()};
  close.focus({preventScroll:true});
}
function showReviewDetail(review) {
  state.refreshDetail=()=>showReviewDetail(review);
  showRecordDetail('评价详情',detailFields([
    ['订单号',review.order_id],['用户',review.display_name],['商品',review.items.map(item=>`${item.product.title} × ${item.quantity}`).join(' / ')],
    ['评价时间',detailDate(review.created_at)],['评价内容',`★ ${review.score}\n${review.content}`],
    ['商家回复',review.reply||t('尚未回复')],['回复时间',detailDate(review.replied_at)],
  ]));
}
function showReturnDetail(item) {
  state.refreshDetail=()=>showReturnDetail(item);
  showRecordDetail('售后详情',detailFields([
    ['订单号',item.order_id],['用户',item.customer_name],['商品',item.items.map(line=>`${line.product.title} × ${line.quantity}`).join(' / ')],
    ['状态',t(returnStatusLabel(item.status))],['退货原因',item.reason],['申请时间',detailDate(item.created_at)],
    ['审核说明',item.review_note||null],['审核时间',detailDate(item.reviewed_at)],['退款编号',item.refund_id],
    ['退款金额',item.refund_id?money(item.refund_amount,item.currency):null],['退款时间',detailDate(item.refunded_at)],
    ['库存回补',item.refund_id?t(item.restock?'是':'否'):null],['处理说明',item.refund_note],
  ]));
}
function runType(type) {
  return t(type==='product_listing'?'上架 Agent':type==='customer_service'?'客服 Agent':'导购 Agent');
}
function usageSource(usage) {
  return t({rules:'规则处理，未调用模型',local_fallback:'本地兜底，未调用模型',provider:'模型返回用量',
    unreported:'模型未返回用量',unavailable:'模型调用未成功，未获用量'}[usage?.source]||'未记录');
}
async function showAgentRun(id) {
  try {
    const {data}=await api(`/merchant/agent-runs/${encodeURIComponent(id)}`),usage=data.usage;
    state.refreshDetail=()=>showAgentRun(id);
    showRecordDetail('运行详情',detailFields([
      ['运行编号',data.id],['Agent',runType(data.agent_type)],['运行时间',detailDate(data.created_at)],
      ['处理耗时',data.latency_ms==null?t('未记录'):data.latency_ms+' ms'],
      ...(data.langfuse_trace_id?[['Langfuse Trace',data.langfuse_trace_id]]:[]),
      ['置信度',`${Math.round(data.confidence*100)}%`],['模型',usage?.model||usageSource(usage)],
      ['输入 Token',usage?.prompt_tokens??t('未记录')],['输出 Token',usage?.completion_tokens??t('未记录')],
      ['总 Token',usage?.total_tokens??t('未记录')],['处理步骤',data.trace.map(t).join('\n')],
      ...(data.content_visible?[['输入内容',data.input_text],['输出内容',data.output_text]]:[]),
    ])+`<p class="form-note">${usageSource(usage)}</p>${data.content_visible?'':`<p class="form-note">${t('仅展示运行统计，其他账号的对话正文不公开。')}</p>`}<div class="lf-run-actions"><button class="outline-btn" id="run-curate-ds">${t('加入回归数据集')}</button><button class="outline-btn" id="run-enqueue-ann">${t('加入人工标注队列')}</button></div>`,'agent-run-detail');
    $('#run-curate-ds').onclick=async e=>{
      e.target.disabled=true;
      try{await api(`/merchant/langfuse/datasets/from-run/${encodeURIComponent(id)}`,{method:'POST',body:JSON.stringify({})});toast(t('已加入回归数据集'));loadMerchant()}
      catch(err){toast(err.message);e.target.disabled=false}
    };
    $('#run-enqueue-ann').onclick=async e=>{
      e.target.disabled=true;
      try{await api(`/merchant/langfuse/annotations/enqueue/${encodeURIComponent(id)}`,{method:'POST',body:JSON.stringify({reason:'商家工作台手动加入标注'})});toast(t('已加入人工标注队列'));loadMerchant()}
      catch(err){toast(err.message);e.target.disabled=false}
    };
  } catch(error) {if(error.name!=='AbortError')toast(error.message)}
}
