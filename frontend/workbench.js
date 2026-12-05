let productDataChart = null;
const merchantPages = {
  overview:'工作台概览', products:'商品目录', data:'商品数据', orders:'订单处理',
  reviews:'用户评价', returns:'售后处理', agents:'Agent 运行', listing:'商品上架管家'
};

function setMerchantPage(page = 'overview', updateHash = true) {
  if (state.user?.role !== 'merchant') return;
  if (!Object.hasOwn(merchantPages, page)) page = 'overview';
  state.merchantPage = page;
  $('#merchant-page-title').textContent = merchantPages[page];
  $$('[data-merchant-page]').forEach(el => el.classList.toggle('hidden', el.dataset.merchantPage !== page));
  $$('[data-merchant-nav]').forEach(el => {
    const active = el.dataset.merchantNav === page;
    el.classList.toggle('active', active);
    if (active) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current');
  });
  if (updateHash && location.hash !== `#merchant/${page}`) location.hash = `merchant/${page}`;
  if (page === 'data') requestAnimationFrame(renderProductData);
  if (page === 'listing') syncListingStep();
}

function routeWorkbench() {
  if (!location.hash.startsWith('#merchant/')) return;
  if (state.view !== 'merchant') switchView('merchant');
  else setMerchantPage(location.hash.split('/')[1], false);
}

function clearMerchantData() {
  state.merchantProducts = [];
  state.catalogRequest = (state.catalogRequest || 0) + 1;
  state.chartView = 'bar';
  $('#product-data-metric').value = 'count';
  $('#product-data-summary').innerHTML = '';
  productDataChart?.dispose();
  productDataChart = null;
  $('#catalog-search').value = '';
  $('#catalog-status').value = '';
  $$('[data-table-controls] :is(input,select)').forEach(input=>input.value='');
  $('#listing-entry').replaceChildren();
  $('#listing-entry').hidden=false;
  $('#open-listing').setAttribute('aria-expanded','false');
  setListingStep(1);
  syncSegments();
}

function syncSegments(){
  $$('[data-segments]').forEach(group=>{
    const value=document.getElementById(group.dataset.segments).value;
    $$('button',group).forEach(button=>button.setAttribute('aria-pressed',String(button.value===value)));
  });
}

function renderMerchantTable(id, columns, rows){
  const target=document.getElementById(id);
  target.innerHTML=`<div class="record-scroll" role="region" aria-label="${escapeHtml(t(columns[0]))}" tabindex="0"><table class="record-table"><thead><tr>${columns.map(label=>`<th scope="col">${t(label)}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(({search,status='',date='',cells})=>`<tr data-record data-search="${escapeHtml(search.toLowerCase())}" data-status="${escapeHtml(status)}" data-date="${escapeHtml(date)}">${cells.map(cell=>`<td>${cell}</td>`).join('')}</tr>`).join('')}</tbody></table></div><p class="record-empty hidden" role="status">没有匹配记录</p>`;
  filterMerchantTable($(`[data-table-controls="${id}"]`));
}

function filterMerchantTable(toolbar){
  const target=document.getElementById(toolbar.dataset.tableControls);
  const value=selector=>$(selector,toolbar)?.value||'';
  const query=value('[data-record-query]').trim().toLowerCase(),status=value('[data-record-status]');
  const from=value('[data-record-from]'),to=value('[data-record-to]');
  let shown=0;
  for(const row of $$('[data-record]',target)){
    const {search,status:current,date}=row.dataset;
    row.hidden=!(search.includes(query)&&(!status||status===current)&&(!from||date>=from)&&(!to||date<=to));
    if(!row.hidden)shown++;
  }
  const editor=$('#review-reply-row',target);
  if(editor)editor.hidden=editor.previousElementSibling.hidden;
  $('.record-empty',target)?.classList.toggle('hidden',shown>0);
}

function renderProductData() {
  if (state.user?.role !== 'merchant' || state.view !== 'merchant' || state.merchantPage !== 'data') return;
  const products = (state.merchantProducts || []).filter(p => p.status !== 'DELETED');
  const metric = $('#product-data-metric').value, mode = state.chartView === 'donut' ? 'donut' : 'bar';
  const groups = new Map();
  for (const product of products) {
    const category = product.category.split(' / ')[0];
    if (!groups.has(category)) groups.set(category, {name:category, count:0, stock:0, favorite_users:0, products:[]});
    const group = groups.get(category);
    group.count++; group.stock += product.stock; group.favorite_users += product.favorite_users || 0;
    group.products.push(product);
  }
  const data = [...groups.values()].sort((a,b) => b[metric] - a[metric] || a.name.localeCompare(b.name,'zh'));
  const total = data.reduce((sum, item) => sum + item[metric], 0);
  const metricName = t({count:'商品数量',stock:'库存数量',favorite_users:'商品收藏人数'}[metric]);
  $$('[data-chart-view]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.chartView === mode)));
  $('#product-data-summary').innerHTML = data.map((item,index) => `<tr data-category-index="${index}" tabindex="0"><th scope="row">${escapeHtml(t(item.name))}</th><td>${item.count}</td><td>${item.stock}</td><td>${item.favorite_users}</td></tr>`).join('');
  $('#product-data-empty').classList.toggle('hidden', total > 0);
  const target = $('#product-data-chart');
  target.classList.toggle('hidden', total === 0);
  if (!total) { productDataChart?.clear(); return; }
  target.style.height = `${mode === 'bar' ? Math.max(400,data.length*32+60) : 390}px`;
  target.setAttribute('aria-label', `${t(merchantPages.data)} · ${t(mode === 'bar'?'平面图':'环状图')} · ${metricName}: ${total}`);
  if (!productDataChart) productDataChart = echarts.init(target, null, {renderer:'canvas'});
  const css = getComputedStyle(target);
  const [ink,muted,line,surface,focus] = ['--ink','--muted','--line','--surface','--focus'].map(key=>css.getPropertyValue(key).trim());
  const colors = ['#83aaff','#bd9ef3','#ef94c2','#f5ba80','#73c9d6','#afc58a','#d6a7df'];
  const compact=target.clientWidth < 540;
  const option = {color:colors, animation:!motionPreference.matches&&!document.hidden, animationDuration:300,
    textStyle:{fontFamily:'Noto Sans SC, sans-serif',color:ink},
    tooltip:{trigger:mode==='bar'?'axis':'item',axisPointer:{type:'shadow',shadowStyle:{color:'#c2bbff18'}},
      renderMode:'richText',confine:true,backgroundColor:surface,borderColor:line,textStyle:{color:ink}},
    aria:{enabled:true}};
  if (mode === 'bar') {
    option.grid = {left:4, right:38, top:16, bottom:26,containLabel:true};
    option.xAxis = {type:'value',minInterval:1,splitNumber:compact?3:5,axisLabel:{color:muted},
      splitLine:{lineStyle:{color:line,type:'dashed'}}};
    option.yAxis = {type:'category', inverse:true, data:data.map(item=>t(item.name)), axisTick:{show:false},triggerEvent:true,
      axisLine:{lineStyle:{color:line}},axisLabel:{width:compact?88:148,overflow:'break',color:ink}};
    option.series = [{type:'bar', name:metricName, data:data.map((item,index)=>({value:item[metric],itemStyle:{color:colors[index%colors.length]}})),
      itemStyle:{borderRadius:[0,4,4,0]},barMaxWidth:18,label:{show:true,position:'right',color:ink},
      blur:{itemStyle:{opacity:.34}},emphasis:{focus:'self',itemStyle:{borderColor:focus,borderWidth:2},label:{fontWeight:'bold',color:focus}}}];
  } else if (mode === 'donut') {
    option.legend = {type:'scroll',bottom:8,left:8,right:8,textStyle:{color:ink},
      pageTextStyle:{color:muted},pageIconColor:ink,pageIconInactiveColor:line};
    option.series = [{type:'pie',name:metricName,radius:['49%','71%'],center:['50%','46%'],
      label:{show:false},itemStyle:{borderColor:surface,borderWidth:2},blur:{itemStyle:{opacity:.38}},
      emphasis:{focus:'self',scale:true,scaleSize:5,itemStyle:{borderWidth:2,borderColor:focus}},
      data:data.filter(item=>item[metric]>0).map(item=>({name:t(item.name),value:item[metric]}))}];
    option.title = {text:String(total),subtext:metricName,left:'center',top:'39%',padding:0,itemGap:5,
      textStyle:{fontSize:26,color:ink},subtextStyle:{color:muted,fontSize:11}};
  }
  productDataChart.setOption(option, true);
  productDataChart.resize();
  const seriesData=mode==='donut'?data.filter(item=>item[metric]>0):data;
  function highlight(index) {
    productDataChart.dispatchAction({type:'downplay',seriesIndex:0});
    $$('#product-data-summary tr').forEach(row=>row.classList.toggle('highlighted',Number(row.dataset.categoryIndex)===index));
    const chartIndex=seriesData.indexOf(data[index]);
    if(chartIndex>=0){productDataChart.dispatchAction({type:'highlight',seriesIndex:0,dataIndex:chartIndex});productDataChart.dispatchAction({type:'showTip',seriesIndex:0,dataIndex:chartIndex})}
    else productDataChart.dispatchAction({type:'hideTip'});
  }
  $$('#product-data-summary tr').forEach(row=>{
    row.onmouseenter=row.onfocus=()=>highlight(Number(row.dataset.categoryIndex));
    row.onmouseleave=row.onblur=()=>highlight(-1);
  });
  productDataChart.off('mouseover');productDataChart.off('globalout');
  productDataChart.on('mouseover',event=>{
    const index=event.componentType==='yAxis'?data.findIndex(item=>t(item.name)===event.value):
      event.componentType==='series'?data.indexOf(seriesData[event.dataIndex]):-1;
    if(index>=0)highlight(index);
  });
  productDataChart.on('globalout',()=>highlight(-1));
}

function bindWorkbench() {
  const rail=$('#merchant-nav-toggle');
  rail.onclick=()=>{
    const collapsed=rail.closest('.workbench-shell').classList.toggle('rail-collapsed');
    rail.setAttribute('aria-expanded',String(!collapsed));
    rail.setAttribute('aria-label',collapsed?'展开导航':'折叠导航');
    rail.title=rail.getAttribute('aria-label');
    rail.innerHTML=`<i data-lucide="${collapsed?'panel-left-open':'panel-left-close'}"></i>`;
    lucide.createIcons();
  };
  $$('[data-segments]').forEach(group=>{
    const select=document.getElementById(group.dataset.segments);
    select.tabIndex=-1;select.setAttribute('aria-hidden','true');
    group.replaceChildren(...[...select.options].map(option=>{
      const button=document.createElement('button');
      button.type='button';button.value=option.value;button.textContent=option.textContent;
      button.onclick=()=>{select.value=button.value;select.dispatchEvent(new Event('change'))};
      return button;
    }));
    select.addEventListener('change',syncSegments);
  });
  syncSegments();
  $$('[data-table-controls]').forEach(toolbar=>toolbar.oninput=()=>filterMerchantTable(toolbar));
  $$('[data-chart-view]').forEach(button => button.onclick = () => {state.chartView=button.dataset.chartView;renderProductData()});
  $('#product-data-metric').onchange = renderProductData;
  window.addEventListener('hashchange', routeWorkbench);
  new ResizeObserver(([entry]) => {
    if(productDataChart&&entry.contentRect.width){
      const wasCompact=productDataChart.getWidth()<540;
      if(wasCompact!==(entry.contentRect.width<540))renderProductData();
      else productDataChart.resize();
    }
  }).observe($('#product-data-chart'));
  motionPreference.addEventListener('change',renderProductData);
  document.addEventListener('visibilitychange',()=>{
    if(productDataChart)productDataChart.setOption({animation:!document.hidden&&!motionPreference.matches});
  });
}
