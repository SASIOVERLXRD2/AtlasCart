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
  target.style.height = `${mode === 'bar' ? Math.max(420,data.length*30+60) : 440}px`;
  target.setAttribute('aria-label', `${merchantPages.data} · ${mode === 'bar'?'平面图':'环状图'} · ${metricName}共 ${total}`);
  if (!productDataChart) productDataChart = echarts.init(target, null, {renderer:'canvas'});
  const colors = ['#247f73','#e37961','#4c81b5','#d9a73e','#7d6aa1','#5b9948','#ba6684'];
  const option = {color:colors, animationDuration:350, textStyle:{fontFamily:'Noto Sans SC, sans-serif'},
    tooltip:{trigger:mode==='bar'?'axis':'item',axisPointer:{type:'shadow'},renderMode:'richText'}, aria:{enabled:true}};
  if (mode === 'bar') {
    option.grid = {left:8, right:44, top:16, bottom:30,containLabel:true};
    option.xAxis = {type:'value', minInterval:1};
    option.yAxis = {type:'category', inverse:true, data:data.map(item=>t(item.name)), axisTick:{show:false},triggerEvent:true,
      axisLabel:{width:state.lang==='en'?132:100,overflow:'break'}};
    option.series = [{type:'bar', name:metricName, data:data.map((item,index)=>({value:item[metric],itemStyle:{color:colors[index%colors.length]}})),
      barMaxWidth:18, label:{show:true, position:'right'}, blur:{itemStyle:{opacity:.2}},
      emphasis:{focus:'self',itemStyle:{color:'#106b59',borderColor:'#164b40',borderWidth:2,shadowBlur:16,shadowColor:'rgba(16,107,89,.4)'},label:{fontWeight:'bold',fontSize:15}}}];
  } else if (mode === 'donut') {
    option.legend = {type:'scroll', bottom:0};
    option.series = [{type:'pie', name:metricName, radius:['42%','68%'], center:['50%','44%'],
      label:{show:false},blur:{itemStyle:{opacity:.2}},emphasis:{focus:'self',scale:true,scaleSize:12,label:{show:true,formatter:'{b}\n{c} ({d}%)',fontWeight:'bold'},itemStyle:{borderWidth:3,borderColor:'#fff',shadowBlur:18,shadowColor:'rgba(38,50,56,.4)'}},
      data:data.filter(item=>item[metric]>0).map(item=>({name:t(item.name),value:item[metric]}))}];
    option.title = {text:String(total), subtext:metricName, left:'center', top:'36%', textStyle:{fontSize:26,color:'#263238'}};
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
  $$('[data-chart-view]').forEach(button => button.onclick = () => {state.chartView=button.dataset.chartView;renderProductData()});
  $('#product-data-metric').onchange = renderProductData;
  window.addEventListener('hashchange', routeWorkbench);
  new ResizeObserver(() => productDataChart?.resize()).observe($('#product-data-chart'));
}
