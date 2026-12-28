const FRONTEND_BUILD = '2026-12-05-ojo';
const API = 'http://127.0.0.1:8188/api/v1';
const state = { region:'CN', lang:'zh', products:[], favorites:[], cart:[], selectedCartIds:[], checkoutItems:[], searchHistory:[], listingDrafts:null, listingDraftId:null, query:'', view:'store', layout:'grid', token:localStorage.getItem('atlas_token')||'', user:null, pendingView:'', productRequest:0, merchantRequest:0, conversations:{shopping:'',support:''}, chatChannel:'shopping', identityVersion:0, chatBusy:false, memoryReady:true };
const $ = (s, root=document) => root.querySelector(s);
const $$ = (s, root=document) => [...root.querySelectorAll(s)];
const motionPreference = matchMedia('(prefers-reduced-motion: reduce)');
state.region=['CN','US','JP'].includes(localStorage.getItem('atlas_region'))?localStorage.getItem('atlas_region'):'CN';
state.lang={CN:'zh',US:'en',JP:'ja'}[state.region];
function apiError(body){ if(Array.isArray(body.detail)) return body.detail.map(x=>x.msg||x.message||String(x)).join('；'); return body.detail||body.message||'请求失败'; }
const pendingRequests = new Set();
async function api(path, options={}) {
  const token=state.token, version=state.identityVersion, controller=new AbortController();
  const headers={'Content-Type':'application/json',...(options.headers||{})};
  if(token)headers.Authorization=`Bearer ${token}`;
  pendingRequests.add(controller);
  try {
    const response=await fetch(API+path,{...options,headers,signal:controller.signal});
    const body=await response.json().catch(()=>({}));
    if(version!==state.identityVersion)throw new DOMException('', 'AbortError');
    if(!response.ok){
      const error=new Error(apiError(body));error.status=response.status;
      if(response.status===401&&token&&!path.startsWith('/auth/')){
        setIdentity();showAuth();
      }
      throw error;
    }
    return body;
  } catch(error) {
    if(error.name==='AbortError'){const stale=new Error('');stale.name='AbortError';throw stale}
    throw error;
  } finally {pendingRequests.delete(controller)}
}
function resetPrivateState(){
  state.identityVersion++;
  state.refreshDetail=null;
  pendingRequests.forEach(controller=>controller.abort());
  state.productRequest++;state.merchantRequest++;
  state.products=[];state.cart=[];state.favorites=[];state.selectedCartIds=[];state.checkoutItems=[];state.searchHistory=[];state.listingDrafts=null;state.listingDraftId=null;state.query='';
  $('#search-input').value='';
  state.pendingView='';state.conversations={shopping:'',support:''};state.chatChannel='shopping';state.chatBusy=false;state.memoryReady=true;state.searchHistoryRequest=(state.searchHistoryRequest||0)+1;state.compareRequest=(state.compareRequest||0)+1;
  state.catalogProducts=[];clearTimeout(window.catalogSearchTimer);
  clearMerchantData();
  ['orders-list','favorites-list','merchant-kpis','merchant-orders','merchant-reviews','merchant-returns','agent-runs','agent-metrics','langfuse-lifecycle','analytics','catalog-body','catalog-counts','listing-result'].forEach(id=>{const el=$(`#${id}`);if(el)el.innerHTML=''});
  $('#favorite-count').textContent='0';
  $('#chat-messages').innerHTML='';addChat('你好！告诉我你想买什么、预算多少、准备寄到哪里？','assistant');
  $('#support-messages').innerHTML='';addChat('你好！请提供平台订单号或完整运单号，我可以查询订单、物流与退货退款进度。','assistant','support');
  selectChatChannel('shopping');
  $('#chat-input').value='';$('#chat-input').disabled=false;$('#chat-form button').disabled=false;
  setGuideOpen(false);$('#modal').classList.add('hidden');$('#modal-content').innerHTML='';
  updateCartCount();switchView('store');
  renderSearchHistory();
}
function updateRoleUI(){
  const consumer=state.user?.role==='consumer',merchant=state.user?.role==='merchant';
  $$('.consumer-only,[data-view="orders"],[data-view="favorites"]').forEach(el=>el.classList.toggle('hidden',!consumer));
  $$('[data-view="merchant"]').forEach(el=>el.classList.toggle('hidden',!merchant));
  $('#open-cart').classList.toggle('hidden',merchant);
  $('#open-support').classList.toggle('hidden',merchant);
  $('[data-chat-channel="support"]').classList.toggle('hidden',merchant);
  $('#login-button').classList.toggle('hidden',!!state.user);
  $('#register-button').classList.toggle('hidden',!!state.user);
  $('#user-avatar').classList.toggle('hidden',!state.user);
  $('#user-avatar').textContent=state.user?.display_name.slice(0,1).toUpperCase()||'D';
  renderProducts();
}
function setIdentity(data=null,persist=true){
  resetPrivateState();state.token=data?.token||'';state.user=data?.user||null;
  if(persist){if(state.token)localStorage.setItem('atlas_token',state.token);else localStorage.removeItem('atlas_token')}
  // The former global key has no reliable owner and must never be restored.
  localStorage.removeItem('atlas_conversation');
  if(state.user){
    for(const channel of ['shopping','support'])state.conversations[channel]=localStorage.getItem(`atlas_conversation_${state.user.id}_${channel}`)||'';
    localStorage.removeItem(`atlas_conversation_${state.user.id}`);
    state.memoryReady=false;$('#chat-input').disabled=true;$('#chat-form button').disabled=true;
  }
  updateRoleUI();
}
async function hydrateIdentity(){
  if(!state.user)return;
  const version=state.identityVersion;
  if(state.user.role==='consumer'){
    await loadCart();if(version!==state.identityVersion)return;
    await loadFavorites(false);if(version!==state.identityVersion)return;
    await loadSearchHistory();if(version!==state.identityVersion)return;
  }
  try{
    await restoreConversation('shopping');
    if(state.user?.role==='consumer'&&version===state.identityVersion)await restoreConversation('support');
  }finally{
    if(version===state.identityVersion){state.memoryReady=true;$('#chat-input').disabled=false;$('#chat-form button').disabled=false}
  }
}
function money(n,currency){return new Intl.NumberFormat({zh:'zh-CN',en:'en-US',ja:'ja-JP'}[state.lang],{style:'currency',currency}).format(n/(currency==='JPY'?1:100))}
function iconFor(p){return p.category==='数码配件'?'◒':p.category==='户外生活'?'◌':'◆'}
function toast(msg){if(!msg)return;const el=$('#toast');el.textContent=t(msg);el.classList.add('show');setTimeout(()=>el.classList.remove('show'),2600)}
function updateCartCount(){ $('#cart-count').textContent=state.cart.reduce((total,item)=>total+item.quantity,0); }
async function persistCart(showError=true){
  if(!state.user||state.user.role!=='consumer') return true;
  try{await api('/store/cart',{method:'PUT',body:JSON.stringify({region:state.region,items:state.cart})});return true}catch(error){if(showError)toast(error.message);return false}
}
async function loadCart(){
  if(!state.user||state.user.role!=='consumer'){state.cart=[];state.selectedCartIds=[];updateCartCount();return false}
  try{const result=await api('/store/cart');state.cart=result.data.items.map(item=>({product_id:item.product.id,quantity:item.quantity}));state.region=result.data.region.code;state.lang={CN:'zh',JP:'ja',US:'en'}[state.region];localStorage.setItem('atlas_region',state.region);applyLocale();state.selectedCartIds=state.cart.map(item=>item.product_id);updateCartCount();return true}catch(error){if(error.name!=='AbortError')toast(error.message);return false}
}
async function changeMarket(region){
  const select=$('#region-select'),buttons=$$('[data-market-option]');
  if(select.disabled)return;
  const focused=document.activeElement,restoreFocus=focused===select||buttons.includes(focused);
  const interactions=new AbortController();
  let focusTaken=false;
  if(restoreFocus){
    const noteInteraction=()=>{focusTaken=true};
    for(const type of ['focusin','pointerdown'])document.addEventListener(type,noteInteraction,{capture:true,signal:interactions.signal});
  }
  const version=state.identityVersion,view=state.view;
  select.disabled=true;
  buttons.forEach(button=>button.disabled=true);
  try{
    state.region=region;state.lang={CN:'zh',US:'en',JP:'ja'}[region];
    localStorage.setItem('atlas_region',region);applyLocale();syncAgentState();
    const modalOpen=!$('#modal').classList.contains('hidden'),chatDraft=$('#chat-input').value;
    const checkout=modalOpen?$('#checkout-form'):null,values=checkout?Object.fromEntries(new FormData(checkout)):null;
    const draftValues=$$('[data-draft-copy]').map(form=>({id:form.dataset.draftCopy,fields:Object.fromEntries(new FormData(form))}));
    await persistCart();
    await Promise.all([loadProducts(),loadFavorites(state.view==='favorites')]);
    if(state.view==='merchant'){
      await loadMerchant();setMerchantPage(state.merchantPage,false);
      for(const saved of draftValues){
        const form=$$('[data-draft-copy]').find(form=>form.dataset.draftCopy===saved.id);
        if(form)for(const [key,value]of Object.entries(saved.fields))form.elements[key].value=value;
      }
    }
    if(state.view==='orders')await loadOrders();
    if(modalOpen&&$('#detail-close')&&state.openProductId)await showProductDetail(state.openProductId);
    else if(checkout&&state.cart.length){
      const quote=await api('/store/cart/preview',{method:'POST',body:JSON.stringify({region,items:state.checkoutItems})});
      showCheckout(quote.data);
      for(const [key,value]of Object.entries(values))$('#checkout-form').elements[key].value=value;
    }else if(modalOpen&&($('#close-cart')||$('#cart-select-all')))await showCart(false);
    else if($('#record-close')&&!$('#modal').classList.contains('hidden'))await state.refreshDetail?.();
    if(state.conversations.shopping){
      await restoreConversation('shopping');state.memoryReady=true;
      $('#chat-input').disabled=false;$('#chat-form button').disabled=state.chatBusy;
    }
    selectChatChannel(state.chatChannel);
    $('#chat-input').value=chatDraft;
  }catch(error){toast(error.message)}finally{
    interactions.abort();
    select.disabled=false;
    buttons.forEach(button=>button.disabled=false);
    if(restoreFocus&&!focusTaken&&document.activeElement===document.body&&
       version===state.identityVersion&&view===state.view&&$('#modal').classList.contains('hidden')&&$('#guide-drawer').inert){
      const target=select.getClientRects().length?select:buttons.find(button=>button.dataset.marketOption===state.region);
      if(target?.getClientRects().length)target.focus({preventScroll:true});
    }
  }
}
function switchView(view){
  if((view==='orders'||view==='favorites'||view==='merchant')&&!state.user){state.pendingView=view;showAuth();return}
  if(view==='merchant'&&state.user.role!=='merchant'){toast('当前账号只能查看用户页面');return}
  if((view==='orders'||view==='favorites')&&state.user.role!=='consumer'){toast('当前账号只能查看商家后台');return}
  state.view=view;document.body.dataset.view=view;document.body.classList.toggle('auth-screen',view==='auth');syncAgentState();
  $$('.view').forEach(x=>x.classList.toggle('active-view',x.id===`${view}-view`));
  $$('.nav-btn').forEach(x=>{
    x.classList.toggle('active',x.dataset.view===view);
    if(x.dataset.view===view)x.setAttribute('aria-current','page');else x.removeAttribute('aria-current');
  });
  if(view==='orders')loadOrders();
  if(view==='favorites')loadFavorites();
  if(view==='merchant'){setMerchantPage(location.hash.startsWith('#merchant/')?location.hash.split('/')[1]:'overview');loadMerchant()}
  else if(view!=='auth'&&location.hash.startsWith('#merchant/'))history.replaceState(null,'',`#${view}`);
  scheduleCarousel();window.scrollTo({top:0,behavior:'instant'});
}
function navigateConsumer(view){
  if(view==='store'||state.user?.role==='consumer'){
    if(location.hash!==`#${view}`)history.pushState(null,'',`#${view}`);
  }
  switchView(view);
}
function routeConsumer(){
  const view=location.hash.slice(1);
  if(['store','orders','favorites'].includes(view)&&state.view!==view)switchView(view);
}
function renderSearchHistory(){
  const box=$('#search-history');if(!box)return;
  if(!state.user||state.user.role!=='consumer'||!state.searchHistory.length){box.classList.add('hidden');box.innerHTML='';return}
  box.classList.remove('hidden');box.innerHTML=`<span>最近搜索</span>${state.searchHistory.map(item=>`<button data-history-query="${escapeHtml(item.query)}">${escapeHtml(item.query)}</button>`).join('')}<button class="clear-history" id="clear-search-history">清空</button>`;
  $$('[data-history-query]',box).forEach(button=>button.onclick=()=>{state.query=button.dataset.historyQuery;$('#search-input').value=state.query;loadProducts()});
  $('#clear-search-history').onclick=async()=>{try{await api('/store/search-history',{method:'DELETE'});state.searchHistoryRequest=(state.searchHistoryRequest||0)+1;state.searchHistory=[];renderSearchHistory()}catch(error){toast(error.message)}};
}
async function loadSearchHistory(){
  if(state.user?.role!=='consumer'){state.searchHistory=[];renderSearchHistory();return}
  const request=state.searchHistoryRequest=(state.searchHistoryRequest||0)+1;
  try{const result=await api('/store/search-history');if(request!==state.searchHistoryRequest)return;state.searchHistory=result.data;renderSearchHistory()}catch(error){if(error.name!=='AbortError')toast(error.message)}
}
function renderProducts(){
  const wrap=$('#product-grid'), merchant=state.user?.role==='merchant';
  const products=$('#in-stock-only').checked?state.products.filter(p=>p.stock>0):state.products;
  wrap.classList.toggle('list-layout',state.layout==='list');
  $('#product-count').textContent=products.length;
  $('#empty-state').classList.toggle('hidden',products.length>0);
  wrap.innerHTML=products.map(p=>{
    const saved=state.favorites.some(item=>item.id===p.id),label=saved?'取消收藏':'收藏';
    return `<article class="product-card" data-detail="${p.id}"><div class="product-image">
      <span class="tag">${escapeHtml(p.tags[0]||'精选')}</span>${productImage(p)}
      ${merchant?'':`<button class="heart ${saved?'selected':''}" data-favorite="${p.id}" aria-label="${label}" title="${label}" aria-pressed="${saved}"><i data-lucide="heart"></i></button>`}
      ${p.images?.length>1?`<div class="gallery-count">${p.images.length} 张商品图片</div>`:''}</div>
      <div class="product-info"><h3><button class="product-title" data-open-product="${p.id}">${escapeHtml(p.title)}</button></h3><p>${escapeHtml(p.description)}</p>
      ${p.recommendation_reason?`<small class="recommendation-reason">✦ ${escapeHtml(p.recommendation_reason)}</small>`:''}
      <div class="meta-row"><span class="delivery">${p.stock>0?'有库存':'补货中'}</span><span class="rating">★ ${p.rating}</span></div>
      <div class="meta-row"><span class="price">${money(p.price,p.currency)} <small>${p.currency}</small></span><button class="compare" data-compare="${p.id}"><i data-lucide="scale"></i>对比</button></div>
      <div class="card-actions ${merchant?'hidden':''}"><button class="add" data-add="${p.id}" ${p.stock?'':'disabled'}><i data-lucide="shopping-cart"></i>加入购物车</button></div></div></article>`;
  }).join('');
  $$('[data-add]',wrap).forEach(b=>b.onclick=()=>addCart(Number(b.dataset.add)));
  $$('[data-favorite]',wrap).forEach(b=>b.onclick=()=>toggleFavorite(Number(b.dataset.favorite)));
  $$('[data-open-product]',wrap).forEach(b=>b.onclick=()=>showProductDetail(Number(b.dataset.openProduct)));
  $$('[data-detail]',wrap).forEach(card=>card.onclick=e=>{if(!e.target.closest('button'))showProductDetail(Number(card.dataset.detail))});
  $$('[data-compare]',wrap).forEach(b=>b.onclick=()=>showCompare(Number(b.dataset.compare)));
  lucide.createIcons();
}
function productImage(p){
  return p.image?`<img src="${escapeHtml(p.image)}" alt="${escapeHtml(p.title)}" loading="lazy">`:`<div class="product-placeholder">${iconFor(p)}</div>`;
}
async function toggleFavorite(id){
  if(!state.user){showAuth();return}
  if(state.user.role!=='consumer'){toast('商家账号不能收藏商品');return}
  const exists=state.favorites.some(x=>x.id===id),version=state.identityVersion;
  const trigger=document.activeElement, focused=Number(trigger.dataset.favRemove||trigger.dataset.favorite)===id;
  const position=state.favorites.findIndex(p=>p.id===id);
  try{
    await api(`/store/favorites/${id}?region=${state.region}`,{method:exists?'DELETE':'PUT'});
    await loadFavorites(state.view==='favorites');if(version!==state.identityVersion)return;
    if(focused&&document.activeElement===document.body){
      const next=$$('[data-fav-remove]')[Math.min(position,state.favorites.length-1)];
      (state.view==='favorites'?next||$('#favorites-list [data-view="store"]'):$(`[data-favorite="${id}"]`))?.focus();
    }
    toast(exists?'已取消收藏':'已加入收藏');
  }
  catch(e){toast(e.message)}
}
async function loadFavorites(render=true){
  if(state.user?.role!=='consumer'){state.favorites=[];return}
  try{
    state.favorites=(await api(`/store/favorites?region=${state.region}&lang=${state.lang}`)).data;
    renderProducts();if(!render)return;
    const box=$('#favorites-list');
    $('#favorite-count').textContent=state.favorites.length;
    box.innerHTML=state.favorites.length?state.favorites.map(p=>`<article class="product-card">
      <div class="product-image">${productImage(p)}<button class="heart selected" data-fav-remove="${p.id}" aria-label="取消收藏" title="取消收藏"><i data-lucide="heart"></i></button></div>
      <div class="product-info"><h3>${escapeHtml(p.title)}</h3>
      <div class="meta-row"><span class="price">${money(p.price,p.currency)}</span><span class="delivery">${p.status==='ACTIVE'?(p.stock?'有库存':'补货中'):'已下架'}</span></div>
      <div class="card-actions"><button class="add" data-fav-add="${p.id}" ${p.status!=='ACTIVE'||!p.stock?'disabled':''}><i data-lucide="shopping-cart"></i>加入购物车</button></div></div></article>`).join(''):'<div class="empty-state"><i data-lucide="star"></i><h2>还没有收藏商品。</h2><button class="outline-btn" data-view="store">发现商品</button></div>';
    $$('[data-fav-add]',box).forEach(b=>b.onclick=()=>addCart(Number(b.dataset.favAdd)));
    $$('[data-fav-remove]',box).forEach(b=>b.onclick=()=>toggleFavorite(Number(b.dataset.favRemove)));
    $('[data-view="store"]',box)?.addEventListener('click',()=>navigateConsumer('store'));
    lucide.createIcons();
  }catch(e){toast(e.message)}
}
async function loadProducts(){loadShowcase();const request=++state.productRequest;const cat=$('input[name="category"]:checked')?.value||'';const sort=$('#sort-select').value;try{let r;if(state.query.trim())r=await api('/store/search',{method:'POST',body:JSON.stringify({q:state.query,region:state.region,lang:state.lang,category:cat,sort})});else if(sort==='personalized')r=await api(`/store/recommendations?region=${state.region}&lang=${state.lang}&limit=12`);else r=await api(`/store/products?region=${state.region}&lang=${state.lang}&category=${encodeURIComponent(cat)}&sort=${sort}`);if(request!==state.productRequest)return;state.products=r.data;renderProducts();if(state.query.trim()&&state.user?.role==='consumer')loadSearchHistory();}catch(e){if(request===state.productRequest&&e.name!=='AbortError')toast(e.message)}}
async function showCompare(id){
  const request=state.compareRequest=(state.compareRequest||0)+1;
  $('#modal').classList.remove('hidden');$('#modal-content').innerHTML='<h2>商品对比</h2><p id="compare-loading" role="status">正在查找同类商品…</p>';
  try{
    const result=await api(`/store/products/${id}/compare?region=${state.region}&lang=${state.lang}&limit=3`),data=result.data;
    if(request!==state.compareRequest||!$('#compare-loading')||$('#modal').classList.contains('hidden'))return;
    const current=data.items[0],offers=data.external_items;
    const row=(label,local,value)=>`<tr><th scope="row">${label}</th><td>${local}</td>${offers.map(p=>`<td>${value(p)}</td>`).join('')}</tr>`;
    $('#modal-content').innerHTML=`<span class="section-kicker">TAOBAO COMPARISON</span><h2>淘宝同类商品对比</h2><p class="form-note">淘宝页面采集数据 · 人民币基准价 ±30% · 仅展示最近七天记录，同销量口径内优先销量较高商品。</p>${offers.length?'':'<p class="comparison-empty" role="status">暂无可核验的淘宝同类商品记录。需要登录淘宝采集当前价格和销量后才能展示。</p>'}<div class="comparison-scroll"><table class="comparison-matrix"><thead><tr><th scope="col">项目</th><th scope="col">${current.image?`<img src="${escapeHtml(current.image)}" alt="${escapeHtml(current.title)}">`:''}<b>${escapeHtml(current.title)}</b><small>当前平台商品</small></th>${offers.map(p=>`<th scope="col"><b>${escapeHtml(p.title)}</b><small>淘宝 / 天猫</small></th>`).join('')}</tr></thead><tbody>${
      row('价格',money(current.price,current.currency),p=>`${money(p.price,p.currency)}<small>淘宝人民币价 ${money(p.price_cny,'CNY')} CNY</small>`)+
      row('价格口径','平台商品价，不含运费与税费',p=>escapeHtml(p.price_note))+
      row('销量','平台销量与淘宝统计口径不同',p=>escapeHtml(p.sales_text))+
      row('店铺','AtlasCart',p=>escapeHtml(p.shop_name))+
      row('规格',escapeHtml(current.description),p=>escapeHtml(p.sku))+
      row('相似依据',escapeHtml(current.category),p=>escapeHtml(p.similarity_note))+
      row('采集时间','—',p=>escapeHtml(new Date(p.captured_at).toLocaleString()))+
      row('来源','本平台商品',p=>`<a href="${escapeHtml(p.source_url)}" target="_blank" rel="noopener noreferrer">查看淘宝商品</a>`)
    }</tbody></table></div><div class="form-actions"><a class="outline-btn" href="${escapeHtml(data.search_url)}" target="_blank" rel="noopener noreferrer">去淘宝查看同类商品</a><button class="primary-btn" id="compare-close">关闭</button></div>`;
    $('#compare-close').onclick=()=>$('#modal').classList.add('hidden');
  }catch(error){if(request===state.compareRequest&&$('#compare-loading'))$('#compare-loading').textContent=error.message||'对比加载失败，请关闭后重试。'}
}
async function showProductDetail(id){
  state.openProductId=id;
  $('#modal').classList.remove('hidden');
  $('#modal-content').innerHTML='<h2>商品详情</h2><p id="product-detail-loading" role="status">正在加载商品…</p><div class="form-actions"><button class="outline-btn" id="detail-close">关闭</button></div>';
  $('#detail-close').onclick=closeProductDetail;
  const loading=$('#product-detail-loading');
  let p;
  try{
    p=(await api(`/store/products/${id}?region=${state.region}&lang=${state.lang}`)).data;
  }catch(error){
    if($('#product-detail-loading')===loading)loading.textContent=error.status===404?'该商品已下架或不存在。':error.message;
    return;
  }
  if($('#product-detail-loading')!==loading||$('#modal').classList.contains('hidden'))return;
  $('#modal-content').innerHTML=`<span class="section-kicker">PRODUCT DETAIL</span><h2>${escapeHtml(p.title)}</h2>
    ${p.images?.length?`<div class="product-gallery"><img id="gallery-main" src="${escapeHtml(p.images[0])}" alt="${escapeHtml(p.title)} 图片 1"><div class="gallery-controls"><button id="gallery-prev" aria-label="上一张商品图片">‹</button><span id="gallery-position">1 / ${p.images.length}</span><button id="gallery-next" aria-label="下一张商品图片">›</button></div><div class="gallery-thumbnails">${p.images.map((image,index)=>`<button data-gallery-index="${index}" aria-label="查看商品图片 ${index+1}" aria-pressed="${index===0}"><img src="${escapeHtml(image)}" alt="商品图片 ${index+1}"></button>`).join('')}</div></div>`:'<p class="form-note">商家尚未提供商品图片。</p>'}
    <p class="product-description">${escapeHtml(p.description)}</p><div class="product-tags">${p.tags.map(t=>`<span class="status-chip blue">${escapeHtml(t)}</span>`).join('')}</div>
    <dl class="product-detail-facts"><dt>目的地价格</dt><dd>${money(p.price,p.currency)}</dd><dt>预计送达</dt><dd>5–8 天</dd><dt>库存</dt><dd>${p.stock} 件</dd></dl>
    <div class="form-actions"><button class="outline-btn" id="detail-close">关闭</button><button class="primary-btn ${state.user?.role==='merchant'?'hidden':''}" id="detail-add">加入购物车</button></div>`;
  let index=0;
  function selectImage(next){index=(next+p.images.length)%p.images.length;$('#gallery-main').src=p.images[index];$('#gallery-main').alt=`${p.title} 图片 ${index+1}`;$('#gallery-position').textContent=`${index+1} / ${p.images.length}`;$$('[data-gallery-index]').forEach(button=>button.setAttribute('aria-pressed',String(Number(button.dataset.galleryIndex)===index)))}
  if(p.images?.length){$('#gallery-prev').onclick=()=>selectImage(index-1);$('#gallery-next').onclick=()=>selectImage(index+1);$$('[data-gallery-index]').forEach(button=>button.onclick=()=>selectImage(Number(button.dataset.galleryIndex)))}
  $('#detail-close').onclick=closeProductDetail;
  $('#detail-add').onclick=async()=>{if(await addCart(p.id))closeProductDetail()};
}
function closeProductDetail(){
  $('#modal').classList.add('hidden');
  if(location.hash.startsWith('#product/'))history.replaceState(null,'','#store');
}
function routeProduct(){
  const match=/^#product\/([1-9]\d*)$/.exec(location.hash);
  if(!match){if($('#detail-close'))$('#modal').classList.add('hidden');return}
  switchView('store');setGuideOpen(false);
  showProductDetail(Number(match[1]));
}
async function addCart(id){
  if(!state.user){showAuth('login');toast('加入购物车前请先登录');return false}
  if(state.user.role==='merchant'){toast('商家账号不能购买商品');return false}
  const item=state.cart.find(x=>x.product_id===id);
  if(item&&item.quantity>=20){toast('单件商品最多购买 20 件');return false}
  const version=state.identityVersion,previous=state.cart.map(x=>({...x})),selected=[...state.selectedCartIds];
  if(item)item.quantity++;else state.cart.push({product_id:id,quantity:1});
  if(!state.selectedCartIds.includes(id))state.selectedCartIds.push(id);updateCartCount();
  if(!(await persistCart())){if(version===state.identityVersion){state.cart=previous;state.selectedCartIds=selected;updateCartCount()}return false}
  if(version!==state.identityVersion)return false;
  api('/store/events',{method:'POST',body:JSON.stringify({event_type:'cart_add',product_id:id,region:state.region})}).catch(()=>{});
  if(!motionPreference.matches&&!document.hidden){
    const count=$('#cart-count');
    count.getAnimations().forEach(animation=>animation.cancel());
    count.animate([{transform:'scale(1)'},{transform:'scale(1.23)'},{transform:'scale(1)'}],{duration:260,easing:'ease-out'});
  }
  toast('已加入购物车 · 可在结算时查看到手价');return true;
}
function selectedCartItems(){return state.cart.filter(item=>state.selectedCartIds.includes(item.product_id))}
function toggleCartSelection(id,checked){if(checked&&!state.selectedCartIds.includes(id))state.selectedCartIds.push(id);if(!checked)state.selectedCartIds=state.selectedCartIds.filter(itemId=>itemId!==id);showCart(false)}
function toggleAllCart(checked){state.selectedCartIds=checked?state.cart.map(item=>item.product_id):[];showCart(false)}
async function updateCartQuantity(id,delta){const version=state.identityVersion;const item=state.cart.find(x=>x.product_id===id);if(!item)return;const previous=item.quantity;item.quantity=Math.max(0,Math.min(20,item.quantity+delta));if(item.quantity===0){state.cart=state.cart.filter(x=>x.product_id!==id);state.selectedCartIds=state.selectedCartIds.filter(itemId=>itemId!==id)}updateCartCount();if(!(await persistCart())){if(version!==state.identityVersion)return;if(item.quantity===0)state.cart.push({product_id:id,quantity:previous});else item.quantity=previous;state.selectedCartIds=state.cart.map(cartItem=>cartItem.product_id);updateCartCount();return}showCart(false)}
async function removeCartItem(id){const version=state.identityVersion;const previous=state.cart.map(item=>({...item}));state.cart=state.cart.filter(item=>item.product_id!==id);state.selectedCartIds=state.selectedCartIds.filter(itemId=>itemId!==id);updateCartCount();if(!(await persistCart())){if(version!==state.identityVersion)return;state.cart=previous;state.selectedCartIds=previous.map(item=>item.product_id);updateCartCount();return}showCart(false)}
async function showCart(refresh=true){if(!state.user){showAuth('login');toast('查看购物车前请先登录');return}if(state.user?.role==='merchant'){toast('商家账号不能购买商品');return}const box=$('#modal-content');$('#modal').classList.remove('hidden');if(refresh&&state.user&&state.user.role==='consumer'){const loaded=await loadCart();if(!loaded&&!state.user)return}if(!state.cart.length){box.innerHTML='<h2>购物车</h2><p style="color:var(--muted)">购物车还是空的，先去发现一些商品吧。</p><div class="form-actions"><button class="primary-btn" id="close-cart">去逛逛</button></div>';$('#close-cart').onclick=()=>$('#modal').classList.add('hidden');return}const selected=selectedCartItems();const renderCart=(quote)=>{const data=quote?.data;const currency=data?.region?.currency||({CN:'CNY',US:'USD',JP:'JPY'}[state.region]||'CNY');const regionName=data?.region?.name||({CN:'中国大陆',US:'美国',JP:'日本'}[state.region]||state.region);const quotedItems=new Map((data?.items||[]).map(item=>[item.product.id,item]));const allSelected=selected.length===state.cart.length;const lines=state.cart.map(item=>{const product=state.products.find(candidate=>candidate.id===item.product_id);const detail=quotedItems.get(item.product_id);const title=product?.title||detail?.product?.title||`商品 #${item.product_id}`;const checked=state.selectedCartIds.includes(item.product_id);return `<div class="cart-line"><label class="cart-check"><input type="checkbox" data-cart-select="${item.product_id}" ${checked?'checked':''}><span>${escapeHtml(title)} × ${item.quantity}</span></label><span class="cart-line-actions"><button data-cart-dec="${item.product_id}" aria-label="减少 ${escapeHtml(title)}">−</button><b>${detail?money(detail.line_total,currency):'未选择'}</b><button data-cart-inc="${item.product_id}" aria-label="增加 ${escapeHtml(title)}">＋</button><button data-cart-remove="${item.product_id}" aria-label="移除 ${escapeHtml(title)}">移除</button></span></div>`}).join('');box.innerHTML=`<h2>购物车 · ${selected.length} 件已选</h2><div class="cart-select-all"><label><input type="checkbox" id="cart-select-all" ${allSelected?'checked':''}> 全选</label><small>共 ${state.cart.length} 件商品</small></div><div class="cart-lines">${lines}</div>${selected.length?'':`<p class="cart-empty-selection">请至少选择一件商品后再结算。</p>`}<div style="display:grid;gap:7px;margin-top:16px;font-size:13px;color:var(--muted)"><div style="display:flex;justify-content:space-between"><span>选中商品小计</span><b>${money(data?.subtotal||0,currency)}</b></div><div style="display:flex;justify-content:space-between"><span>运费 · ${regionName}</span><b>${money(data?.shipping||0,currency)}</b></div><div style="display:flex;justify-content:space-between"><span>预计税费</span><b>${money(data?.tax||0,currency)}</b></div><div style="display:flex;justify-content:space-between;color:var(--ink);font-size:17px;margin-top:7px"><strong>到手价</strong><strong>${money(data?.total||0,currency)}</strong></div></div><div class="form-actions"><button class="outline-btn" id="continue-cart">继续购物</button><button class="primary-btn" id="checkout-cart" ${selected.length?'':'disabled'}>填写收货信息</button></div>`;$('#cart-select-all').onchange=e=>toggleAllCart(e.target.checked);$$('[data-cart-select]').forEach(input=>input.onchange=e=>toggleCartSelection(Number(input.dataset.cartSelect),e.target.checked));$$('[data-cart-dec]').forEach(button=>button.onclick=()=>updateCartQuantity(Number(button.dataset.cartDec),-1));$$('[data-cart-inc]').forEach(button=>button.onclick=()=>updateCartQuantity(Number(button.dataset.cartInc),1));$$('[data-cart-remove]').forEach(button=>button.onclick=()=>removeCartItem(Number(button.dataset.cartRemove)));$('#continue-cart').onclick=()=>$('#modal').classList.add('hidden');if(selected.length)$('#checkout-cart').onclick=()=>{state.checkoutItems=selected.map(item=>({...item}));showCheckout(data)}};if(!selected.length){renderCart(null);return}try{const q=await api('/store/cart/preview',{method:'POST',body:JSON.stringify({region:state.region,items:selected})});renderCart(q)}catch(e){toast(e.message)}}
function showCheckout(quote){if(state.user?.role==='merchant'){toast('请使用消费者账号下单');return}if(!state.user){showAuth('login');return}const box=$('#modal-content');box.innerHTML=`<h2>确认收货信息</h2><p style="color:var(--muted);font-size:13px">${quote.region.name} · ${money(quote.total,quote.region.currency)} 到手价（模拟支付）</p><p class="form-note">统一发货地址：上海市浦东新区世纪大道1号</p><form id="checkout-form" class="form-grid"><label>收货人<input name="customer_name" required value="${escapeHtml(state.user.display_name)}"></label><label>邮箱<input name="email" type="email" readonly value="${escapeHtml(state.user.email)}"></label><label>收货地址<input name="address" required placeholder="请输入收货地址"></label><div class="form-actions"><button type="button" class="outline-btn" id="back-cart">返回购物车</button><button class="primary-btn">确认下单（模拟）</button></div></form>`;$('#back-cart').onclick=()=>showCart();$('#checkout-form').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));try{const r=await api('/store/orders',{method:'POST',body:JSON.stringify({...data,region:state.region,items:state.checkoutItems.length?state.checkoutItems:state.cart})});const orderedIds=new Set((state.checkoutItems.length?state.checkoutItems:state.cart).map(item=>item.product_id));state.cart=state.cart.filter(item=>!orderedIds.has(item.product_id));state.checkoutItems=[];state.selectedCartIds=state.cart.map(item=>item.product_id);updateCartCount();await loadCart();$('#modal').classList.add('hidden');toast(`订单 ${r.data.id} 已创建`);switchView('orders')}catch(err){toast(err.message)}}}
function selectChatChannel(channel){
  state.chatChannel=channel;
  syncAgentState();
  $$('[data-chat-messages]').forEach(box=>box.classList.toggle('hidden',box.dataset.chatMessages!==channel));
  $$('[data-chat-channel]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.chatChannel===channel)));
  $('#chat-title').textContent=channel==='shopping'?'Atlas 商品导购':'Atlas 售后客服';
  $('#chat-subtitle').textContent=channel==='shopping'?'商品选购与预算建议':'订单物流与退货退款';
  $('#chat-input').value='';$('#chat-input').placeholder=channel==='shopping'?'描述你的购物需求…':'输入平台订单号或运单号…';
  loadChatSuggestions();
}
async function loadChatSuggestions(){
  const box=$('#chat-suggestions'),channel=state.chatChannel,region=state.region,lang=state.lang,version=state.identityVersion;
  const request=state.chatSuggestionRequest=(state.chatSuggestionRequest||0)+1;
  box.replaceChildren();
  if(channel==='support'){
    box.innerHTML='<button>我要退货</button><button>查询退款进度</button>';
  }else if($('#guide-drawer').classList.contains('open')){
    try{
      const {data}=await api(`/store/products?region=${region}&lang=${lang}&sort=rating`);
      if(request!==state.chatSuggestionRequest||version!==state.identityVersion||region!==state.region)return;
      box.innerHTML=data.filter(p=>p.stock>0).slice(0,2).map(p=>`<button data-user-content>${escapeHtml(p.title)}</button>`).join('');
    }catch{ /* Unavailable suggestions never block chat. */ }
  }
}
function syncAgentState(thinking=false){
  const open=$('#guide-drawer').classList.contains('open');
  document.body.dataset.agentState=open?(thinking?'thinking':'open'):'closed';
}
function setGuideOpen(open){
  const drawer=$('#guide-drawer');
  drawer.classList.toggle('open',open);
  drawer.inert=!open;
  $('#guide-scrim').hidden=!open;
  syncAgentState();
}
let guideTrigger;
function closeGuide(){
  setGuideOpen(false);
  if(guideTrigger?.isConnected)guideTrigger.focus();
}
function openGuide(channel='shopping'){
  if(channel==='support'&&state.user?.role!=='consumer'){if(!state.user)showAuth();toast('请登录消费者账号使用售后客服');return}
  if($('#guide-drawer').inert)guideTrigger=document.activeElement;
  setGuideOpen(true);selectChatChannel(channel);$('#chat-input').focus({preventScroll:true});
}
function chatMessages(channel=state.chatChannel){return $(`[data-chat-messages="${channel}"]`)}
function addChat(text,who='user',channel=state.chatChannel,createdAt){
  const m=chatMessages(channel),d=document.createElement('div'),body=document.createElement('div');
  d.className=`chat ${who}`;body.className='chat-text';
  if(who==='user'||!localeText[text])body.setAttribute('data-user-content','');
  body.textContent=text;d.appendChild(body);
  if(createdAt)setChatTime(d,createdAt);
  m.appendChild(d);m.scrollTop=m.scrollHeight;return d;
}
function setChatTime(bubble,value){
  const date=new Date(value);
  if(Number.isNaN(date.getTime()))return;
  const time=bubble.querySelector('time')||document.createElement('time');
  const locale={zh:'zh-CN',en:'en-US',ja:'ja-JP'}[state.lang];
  const today=date.toDateString()===new Date().toDateString();
  time.className='chat-time';time.dateTime=value;time.setAttribute('data-user-content','');
  time.textContent=new Intl.DateTimeFormat(locale,{...(today?{}:{dateStyle:'short'}),timeStyle:'short'}).format(date);
  time.title=new Intl.DateTimeFormat(locale,{dateStyle:'full',timeStyle:'long'}).format(date);
  time.setAttribute('aria-label',time.title);
  if(!time.parentNode)bubble.appendChild(time);
}
function appendChatProducts(container,products,quote){
  if(!products.length)return;
  const cards=document.createElement('div');cards.className='chat-products';
  if(products.length>3&&!quote)cards.classList.add('chat-products-scroll');
  const quantities=new Map(quote?.items.map(item=>[item.product_id,item.quantity]));
  const addLabel=quote?'加入 1 件':'加入';
  cards.innerHTML=products.map(p=>`<div class="mini-product"><div><a href="${escapeHtml(p.url)}" data-chat-product="${p.id}" data-user-content>${escapeHtml(p.title)}</a>${quantities.has(p.id)?` × ${quantities.get(p.id)}`:''}<br><small>${money(p.price,p.currency)}</small></div><button class="${state.user?.role==='merchant'?'hidden':''}" data-chat-add="${p.id}">${addLabel}</button></div>`).join('');
  container.appendChild(cards);
  $$('[data-chat-product]',cards).forEach(link=>link.onclick=event=>{
    if(event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
    event.preventDefault();
    if(location.hash!==link.hash)history.pushState(null,'',link.hash);
    routeProduct();
  });
  $$('[data-chat-add]',cards).forEach(button=>button.onclick=()=>addCart(Number(button.dataset.chatAdd)));
}
function appendBundleQuote(container,quote,historical=false){
  if(!quote)return;
  const market=t({CN:'中国大陆',US:'美国',JP:'日本'}[quote.region]);
  const heading=document.createElement('div');heading.className='chat-quote-market';
  heading.textContent=`${market} · ${quote.currency}`;
  const summary=document.createElement('dl');summary.className='chat-quote';
  const totalLabel=historical?'历史到手价':'预计到手价';
  const amounts=[['商品小计',quote.subtotal],['运费',quote.shipping],['预计税费',quote.tax],[totalLabel,quote.total]];
  summary.innerHTML=amounts.map(([label,value])=>`<div><dt>${t(label)}</dt><dd>${money(value,quote.currency)}</dd></div>`).join('');
  container.append(heading,summary);
}
async function restoreConversation(channel){
  if(!state.user)return;
  const version=state.identityVersion;state.memoryReady=false;
  $('#chat-input').disabled=true;$('#chat-form button').disabled=true;
  try{
    if(!state.conversations[channel]){
      const list=await api(`/store/agent/conversations?channel=${channel}`);
      state.conversations[channel]=list.data[0]?.id||'';
    }
    if(state.conversations[channel]){
      const result=await api(`/store/agent/conversations/${encodeURIComponent(state.conversations[channel])}?region=${state.region}&lang=${state.lang}`);
      if(result.data.channel!==channel)throw Object.assign(new Error('会话类型不匹配'),{status:404});
      chatMessages(channel).innerHTML='';
      result.data.messages.forEach(message=>{
        const container=addChat(message.content,message.role==='user'?'user':'assistant',channel,message.created_at);
        appendChatProducts(container,message.products,message.bundle_quote);
        appendBundleQuote(container,message.bundle_quote,true);
      });
      scrollToChatReply(chatMessages(channel).lastElementChild,channel);
      localStorage.setItem(`atlas_conversation_${state.user.id}_${channel}`,state.conversations[channel]);
    }
  }catch(error){
    if(version!==state.identityVersion)return;
    if(error.status===404){state.conversations[channel]='';localStorage.removeItem(`atlas_conversation_${state.user.id}_${channel}`)}
    else toast(error.message);
  }
}
function scrollToChatReply(reply,channel){
  if(!reply)return;
  const box=chatMessages(channel);
  if(reply.offsetHeight>box.clientHeight)box.scrollTop+=reply.getBoundingClientRect().top-box.getBoundingClientRect().top;
  else box.scrollTop=box.scrollHeight;
}
function attachAgentFeedback(container,runId,ownerId){
  if(!ownerId)return;
  const row=document.createElement('div');row.className='agent-feedback';
  row.innerHTML='<span>这次回答有帮助吗？</span><button data-helpful="true">有帮助</button><button data-helpful="false">没帮助</button>';
  container.appendChild(row);
  $$('button',row).forEach(button=>button.onclick=async()=>{
    if(state.user?.id!==ownerId){toast('请使用本次对话的账号评价');return}
    const buttons=$$('button',row);buttons.forEach(item=>item.disabled=true);
    const helpful=button.dataset.helpful==='true';
    try{await api(`/store/agent-runs/${runId}/feedback`,{method:'POST',body:JSON.stringify({score:helpful?5:2,helpful})});buttons.forEach(item=>item.classList.toggle('selected',item===button));toast('感谢你的反馈')}
    catch(error){if(error.status!==409)buttons.forEach(item=>item.disabled=false);toast(error.message)}
  });
}
async function chat(text,orderId){
  if(state.chatBusy||!state.memoryReady)return;
  const version=state.identityVersion,channel=state.chatChannel;state.chatBusy=true;$('#chat-form button').disabled=true;syncAgentState(true);
  const userBubble=addChat(text,'user',channel,new Date().toISOString());const ownerId=state.user?.role==='consumer'?state.user.id:null;
  try{
    const r=await api(channel==='shopping'?'/store/agent/chat':'/store/agent/support',{method:'POST',body:JSON.stringify({message:text,region:state.region,language:state.lang,conversation_id:state.conversations[channel]||undefined,order_id:orderId,...(channel==='support'?{email:state.user.email}:{})})});
    if(version!==state.identityVersion)return;
    if(r.data.conversation_id){state.conversations[channel]=r.data.conversation_id;localStorage.setItem(`atlas_conversation_${state.user.id}_${channel}`,r.data.conversation_id)}
    if(r.data.user_created_at)setChatTime(userBubble,r.data.user_created_at);
    const d=addChat(r.data.message,'assistant',channel,r.data.created_at);
    appendChatProducts(d,r.data.products,r.data.bundle_quote);
    appendBundleQuote(d,r.data.bundle_quote);
    attachAgentFeedback(d,r.data.run_id,ownerId);scrollToChatReply(d,channel);
  }catch(e){if(version===state.identityVersion&&e.name!=='AbortError')addChat(e.status?e.message:'暂时无法连接客服，请稍后再试。','assistant',channel,new Date().toISOString())}
  finally{if(version===state.identityVersion){state.chatBusy=false;$('#chat-form button').disabled=false;syncAgentState()}}
}
async function applyAuth(data){
  const next=state.pendingView,nextRoute=state.authReturnHash||'#store';
  history.replaceState(null,'',nextRoute);
  setIdentity(data);$('#auth-content').innerHTML='';applyLocale();const version=state.identityVersion;
  await hydrateIdentity();if(version!==state.identityVersion)return;
  loadProducts();
  if(next&&((next==='merchant'&&state.user.role==='merchant')||(['orders','favorites'].includes(next)&&state.user.role==='consumer'))){if(next==='merchant'&&nextRoute.startsWith('#merchant/'))history.replaceState(null,'',nextRoute);switchView(next)}
  else toast(`欢迎回来，${state.user.display_name}`);
}
function showAccount(){if(!state.user){showAuth();return}$('#modal').classList.remove('hidden');$('#modal-content').innerHTML=`<h2>${escapeHtml(state.user.display_name)}</h2><p style="color:var(--muted)">${escapeHtml(state.user.email)} · ${state.user.role==='merchant'?'商家账号':'消费者账号'}</p><div class="form-actions"><button class="outline-btn" id="account-close">关闭</button><button class="primary-btn" id="account-logout">退出登录</button></div>`;$('#account-close').onclick=()=>$('#modal').classList.add('hidden');$('#account-logout').onclick=async()=>{const logoutRequest=api('/auth/logout',{method:'POST'}).catch(()=>{});setIdentity();loadProducts();await logoutRequest;toast('已退出登录')}}
function showAuth(mode='login'){
  const register=mode==='register';
  if(state.view!=='auth'){
    const saved=location.hash.startsWith('#auth/')?history.state?.authReturn:null;
    state.authReturnView=saved?.view||state.view;
    state.authReturnHash=saved?.hash||(location.hash.startsWith('#auth/')?'#store':location.hash);
    state.pendingView=saved?.pendingView||state.pendingView;
  }
  $('#modal').classList.add('hidden');$('#modal-content').innerHTML='';setGuideOpen(false);
  switchView('auth');
  $('#auth-view').classList.toggle('auth-registering',register);
  const modeBadge=$('#auth-mode-badge');if(modeBadge)modeBadge.textContent=register?'新成员通行证':'安全登录通道';
  const hash=`#auth/${register?'register':'login'}`;
  if(location.hash!==hash)history.pushState({authReturn:{view:state.authReturnView,hash:state.authReturnHash,pendingView:state.pendingView}},'',hash);
  document.title=`${t(register?'注册':'登录')} · AtlasCart`;
  $('#auth-content').innerHTML=`<div class="auth-tabs" aria-label="账号"><button aria-pressed="${!register}" class="${register?'':'selected'}" id="auth-login-tab"><i data-lucide="log-in"></i><span>登录</span></button><button aria-pressed="${register}" class="${register?'selected':''}" id="auth-register-tab"><i data-lucide="user-plus"></i><span>注册</span></button></div>
    <div class="auth-form-heading"><span class="auth-form-kicker">${register?'开启新的发现':'很高兴再次见到你'}</span><h2>${register?'创建消费者账号':'登录 AtlasCart'}</h2><p class="auth-intro">${register?'一个账号，收藏、订单与购物建议尽在其中。':'欢迎回来，继续你的全球购物之旅。'}</p></div>
    <form id="auth-form" class="form-grid" aria-busy="false">
    ${register?'<label><span>昵称</span><span class="auth-input"><i data-lucide="user-round"></i><input name="display_name" required minlength="1" maxlength="80" autocomplete="nickname" placeholder="你的名字"></span></label>':''}
    <label><span>邮箱</span><span class="auth-input"><i data-lucide="mail"></i><input name="email" type="email" required autocomplete="email" autocapitalize="none" spellcheck="false" placeholder="name@example.com"></span></label>
    <label><span>密码</span><span class="auth-input password-field"><i data-lucide="lock-keyhole"></i><input name="password" type="password" required minlength="8" autocomplete="${register?'new-password':'current-password'}" placeholder="至少 8 位字符"><button type="button" id="toggle-password" aria-label="显示密码" title="显示密码" aria-pressed="false"><i data-lucide="eye"></i></button></span></label>
    ${register?'<div class="auth-strength" id="auth-strength" data-level="0"><div class="auth-strength-bars" aria-hidden="true"><span></span><span></span><span></span><span></span></div><small id="auth-strength-label">输入至少 8 位密码</small></div>':''}
    ${register?'<input name="captcha_id" type="hidden"><div class="auth-captcha"><label><span>图形验证码</span><input name="captcha_code" required maxlength="6" autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="输入图中 6 位字符" aria-describedby="captcha-status"></label><div class="captcha-row"><img id="captcha-image" alt="注册图形验证码"><button type="button" class="symbol-btn" id="captcha-refresh" title="刷新验证码" aria-label="刷新验证码"><i data-lucide="refresh-cw"></i></button></div><small id="captcha-status" role="status">正在加载…</small></div>':''}
    <p id="auth-error" class="auth-error hidden" role="alert"></p><div class="form-actions"><button type="button" class="outline-btn" id="auth-cancel"><i data-lucide="arrow-left"></i><span>返回商城</span></button><button class="primary-btn" ${register?'disabled':''}><span>${register?'注册并登录':'登录'}</span><i data-lucide="arrow-up-right" class="auth-submit-arrow"></i><i data-lucide="loader-circle" class="auth-submit-spinner"></i></button></div></form>
    ${register?'':'<details class="auth-hint"><summary><i data-lucide="circle-user-round"></i><span>演示账号</span><i data-lucide="chevron-down"></i></summary><div class="auth-demo-options"><button type="button" data-demo-role="consumer"><i data-lucide="shopping-bag"></i><span class="auth-demo-meta"><b>消费者账号</b><small>AI 导购与跨境下单</small></span><i data-lucide="arrow-up-right"></i></button><button type="button" data-demo-role="merchant"><i data-lucide="store"></i><span class="auth-demo-meta"><b>商家账号</b><small>工作台与 AI 上架</small></span><i data-lucide="arrow-up-right"></i></button></div></details>'}`;
  lucide.createIcons();
  const form=$('#auth-form'),submit=$('.primary-btn',form);
  $('#toggle-password').onclick=()=>{
    const shown=form.elements.password.type==='password';
    form.elements.password.type=shown?'text':'password';
    $('#toggle-password').setAttribute('aria-pressed',String(shown));
    $('#toggle-password').setAttribute('aria-label',t(shown?'隐藏密码':'显示密码'));
    $('#toggle-password').title=t(shown?'隐藏密码':'显示密码');
    $('#toggle-password').innerHTML=`<i data-lucide="${shown?'eye-off':'eye'}"></i>`;lucide.createIcons();
  };
  if(register){
    const strengthBox=$('#auth-strength'),strengthLabel=$('#auth-strength-label');
    const updateStrength=()=>{
      const value=form.elements.password.value||'';
      let level=0;
      if(!value)level=0;
      else if(value.length<8)level=1;
      else{
        level=2;
        if(/[A-Za-z]/.test(value)&&/\d/.test(value))level=3;
        if(value.length>=12&&(/[^A-Za-z0-9]/.test(value)||(/[A-Z]/.test(value)&&/[a-z]/.test(value))))level=4;
      }
      strengthBox.dataset.level=String(level);
      strengthLabel.textContent=['输入至少 8 位密码','还需补充长度','密码强度：基础','密码强度：良好','密码强度：极佳'][level];
    };
    form.elements.password.addEventListener('input',updateStrength);
  }
  $$('[data-demo-role]').forEach(button=>button.onclick=()=>{
    const merchant=button.dataset.demoRole==='merchant';
    form.elements.email.value=merchant?'merchant@example.com':'demo@example.com';
    form.elements.password.value=merchant?'merchant1234':'demo1234';
    $$('[data-demo-role]').forEach(other=>other.classList.remove('is-selected'));
    button.classList.add('is-selected');
  });
  let captchaRequest=0,submitting=false;
  const current=()=>$('#auth-form')===form&&state.view==='auth';
  async function refreshCaptcha(){
    const request=++captchaRequest;
    const refreshBtn=$('#captcha-refresh');
    if(refreshBtn){refreshBtn.classList.remove('is-spinning');void refreshBtn.offsetWidth;refreshBtn.classList.add('is-spinning')}
    submit.disabled=true;form.elements.captcha_id.value='';form.elements.captcha_code.value='';
    $('#captcha-image').removeAttribute('src');$('#captcha-status').textContent='正在加载…';
    try{
      const result=await api('/auth/captcha');
      if(!current()||request!==captchaRequest)return;
      form.elements.captcha_id.value=result.data.captcha_id;$('#captcha-image').src=result.data.image;
      $('#captcha-status').textContent='5 分钟内有效';submit.disabled=false;
    }catch(error){if(current()&&request===captchaRequest)$('#captcha-status').textContent=error.message||'加载失败，请刷新'}
  }
  $('#auth-cancel').onclick=()=>closeAuth();
  $$('.auth-tabs button').forEach(tab=>tab.onclick=()=>{
    showAuth(tab.id==='auth-register-tab'?'register':'login');
    document.getElementById(tab.id).focus();
  });
  if(register){$('#captcha-refresh').onclick=()=>{if(!submitting)refreshCaptcha()};refreshCaptcha()}
  form.onsubmit=async event=>{
    event.preventDefault();if(submitting||(register&&!form.elements.captcha_id.value))return;
    submitting=true;submit.disabled=true;form.setAttribute('aria-busy','true');$('#auth-error').classList.add('hidden');
    try{
      const result=await api(register?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(form)))});
      if(current())await applyAuth(result.data);
    }catch(error){
      if(current()&&error.name!=='AbortError'){
        $('#auth-error').textContent=error.message;$('#auth-error').classList.remove('hidden');
        if(register)await refreshCaptcha();
      }
    }finally{submitting=false;if(current()){form.setAttribute('aria-busy','false');submit.disabled=register&&!form.elements.captcha_id.value}}
  };
}
function closeAuth(updateHash=true){
  const view=state.authReturnView||'store';
  if(updateHash)history.replaceState(null,'',state.authReturnHash||'#store');
  state.pendingView='';$('#auth-content').innerHTML='';document.title=`AtlasCart · ${t('跨境好物')}`;
  switchView(view);
}
function routeAuth(){
  if(location.hash.startsWith('#auth/'))showAuth(location.hash==='#auth/register'?'register':'login');
  else if(state.view==='auth')closeAuth(false);
}
async function restoreAuth(){
  if(!state.token){updateRoleUI();return}
  state.memoryReady=false;$('#chat-input').disabled=true;$('#chat-form button').disabled=true;
  const token=state.token;
  try{const user=(await api('/auth/me')).data;setIdentity({token,user});await hydrateIdentity()}
  catch(error){if(error.name!=='AbortError')setIdentity()}
}
function statusLabel(status){return status==='PAID'?'已付款':status==='SHIPPED'?'运输中':status==='COMPLETED'?'已完成':status==='REFUNDED'?'已退款':status}
function returnStatusLabel(status){return status==='REQUESTED'?'待审核':status==='APPROVED'?'审核通过，待退款':status==='REJECTED'?'已拒绝':status==='REFUNDED'?'已退款':status}
async function loadOrders(){
  const version=state.identityVersion;
  try{
    const [orders,returns]=await Promise.all([api('/store/orders'),api('/store/returns')]);
    if(version!==state.identityVersion)return;
    const returnByOrder=new Map();
    for(const item of returns.data)if(!returnByOrder.has(item.order_id))returnByOrder.set(item.order_id,item);
    $('#orders-list').innerHTML=orders.data.length?orders.data.map(o=>{
      const ret=returnByOrder.get(o.id);
      return `<article class="order-card"><header class="order-card-head"><div><h3>${o.id}</h3><time datetime="${escapeHtml(o.created_at)}">${detailDate(o.created_at)}</time></div>
        <span class="status-chip ${o.status==='COMPLETED'?'green':o.status==='REFUNDED'?'gray':o.status==='SHIPPED'?'blue':'orange'}">${t(statusLabel(o.status))}</span></header>
        <div class="order-card-body"><ul class="order-items">${o.items.map(x=>`<li>${productImage(x.product)}<div><b data-user-content>${escapeHtml(x.product.title)}</b><small>${t('数量')} × ${x.quantity}</small><strong>${money(x.line_total,o.currency)}</strong></div></li>`).join('')}</ul>
        <div class="order-summary"><small><span class="order-total-label">订单总额</span> · <span class="order-market">${o.region}</span></small><strong>${money(o.total,o.currency)}</strong><div class="order-checkpoint"><i data-lucide="circle-check"></i><span>订单已付款<br><small>${detailDate(o.created_at)}</small></span></div></div></div>
        <div class="order-actions">
        <button data-timeline="${o.id}"><i data-lucide="route"></i>物流详情</button><button data-support="${o.id}"><i data-lucide="headset"></i>联系客服</button>
        ${o.status!=='REFUNDED'&&(!ret||ret.status==='REJECTED')?`<button class="primary" data-return="${o.id}">申请退货</button>`:''}
        ${o.status==='COMPLETED'&&!o.review?`<button data-review-order="${o.id}">评价订单</button>`:''}
        ${o.review?`<span class="status-chip green">${t(`已评价 ★${o.review.score}`)}</span>`:''}</div>
        ${o.review?`<div class="order-review"><p>${t('我的评价')}：${escapeHtml(o.review.content)}</p>${o.review.reply?`<p class="review-reply">${t('商家回复')}：${escapeHtml(o.review.reply)}</p>`:''}</div>`:''}
        ${ret?`<div class="return-progress"><span class="status-chip ${ret.status==='REFUNDED'?'green':ret.status==='REJECTED'?'gray':'orange'}">${t('售后')}：${t(returnStatusLabel(ret.status))}</span>
        <small data-user-content>${escapeHtml(ret.review_note||ret.reason)}${ret.refund_id?` · ${t('退款')} ${money(ret.refund_amount,ret.currency)}`:''}</small></div>`:''}</article>`;
    }).join(''):'<div class="empty-state">还没有订单，去发现一些适合你的商品吧。</div>';
    $$('[data-timeline]').forEach(b=>b.onclick=()=>showTimeline(b.dataset.timeline));
    $$('[data-support]').forEach(b=>b.onclick=()=>showSupport(b.dataset.support));
    $$('[data-return]').forEach(b=>b.onclick=()=>showReturn(b.dataset.return));
    $$('[data-review-order]').forEach(b=>b.onclick=()=>showOrderReview(b.dataset.reviewOrder));
    lucide.createIcons();
  }catch(error){toast(error.message)}
}
async function renderOrderMap(id){
  const target=$('#order-map'); if(!target)return;
  try{
    const [mapData, config]=await Promise.all([api(`/store/orders/${id}/map`),api('/map/config')]);
    if(!target.isConnected)return;
    const data=mapData.data,points=data.polyline.map(([lng,lat])=>[lng,lat]);
    const notice=$('#map-notice');
    if(notice)notice.textContent=data.message+(data.unresolved.length?` 未定位：${data.unresolved.join('、')}。`:'')+
      ([data.origin,data.destination,...data.checkpoints].some(point=>point.approximate)?' 含城市级或近似定位。':'');
    if(!config.data.js_key){target.innerHTML=`<small>请在 .env 填入 AMAP_JS_KEY 后显示高德地图。<br>${escapeHtml(mapData.data.origin.address)} → ${escapeHtml(mapData.data.destination.address)}</small>`;return}
    if(!points.length){target.innerHTML='<small>物流地点暂未解析出坐标，请查看下方时间线。</small>';return}
    if(!window.AMap){await new Promise((resolve,reject)=>{window._AMapSecurityConfig={securityJsCode:config.data.security_code||''};const script=document.createElement('script');script.src=`https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(config.data.js_key)}`;script.onload=resolve;script.onerror=reject;document.head.appendChild(script)});}
    if(!target.isConnected)return;
    target.innerHTML='';
    const map=new AMap.Map(target,{zoom:5,center:points[0]});
    if(points.length>1)new AMap.BezierCurve({path:shipmentCurvePath(points),strokeColor:'#6244ae',strokeWeight:5,strokeOpacity:.9,map});
    const markers=[data.origin,...data.checkpoints];
    if(data.destination.location)markers.push({...data.destination,address:`收货地址${data.status==='COMPLETED'?'':'（待送达）'}`});
    markers.filter(point=>point.location).forEach(point=>new AMap.Marker({position:point.location,title:point.address+(point.approximate?'（近似位置）':''),map}));
    map.setFitView();
  }catch(error){target.innerHTML='<small>地图暂时不可用，请查看物流时间线。</small>'}
}
function shipmentCurvePath(points){
  const path=[[points[0]]];
  for(let i=0;i<points.length-1;i++){
    const start=points[i],end=points[i+1],before=points[i-1]||start,after=points[i+2]||end;
    if(points.length===2){
      path.push([[(start[0]+end[0])/2-(end[1]-start[1])*.15,(start[1]+end[1])/2+(end[0]-start[0])*.15],end]);
    }else{
      path.push([start.map((value,axis)=>value+(end[axis]-before[axis])/6),end.map((value,axis)=>value-(after[axis]-start[axis])/6),end]);
    }
  }
  return path;
}
async function showTimeline(id){try{const r=await api(`/store/orders/${id}/timeline`);const shipment=r.meta?.shipment||{};$('#modal').classList.remove('hidden');$('#modal-content').innerHTML=`<h2>物流时间线</h2><p class="form-note">统一发货地址：${escapeHtml(r.meta?.ship_from||'上海市浦东新区世纪大道1号')}<br>${shipment.carrier||shipment.tracking_number?`承运商：${escapeHtml(shipment.carrier||'未填写')} · 运单号：${escapeHtml(shipment.tracking_number||'未填写')}`:'商家尚未填写承运商和运单号'}</p><div id="order-map" class="order-map"><small>正在加载高德地图…</small></div><p id="map-notice" class="map-notice"></p><div class="timeline">${r.data.map(x=>`<div class="timeline-item"><b>${escapeHtml(x.title)}</b><small>${escapeHtml(x.detail)}<br>${new Date(x.created_at).toLocaleString()}</small></div>`).join('')}</div><div class="form-actions"><button class="outline-btn" id="timeline-close">关闭</button></div>`;$('#timeline-close').onclick=()=>$('#modal').classList.add('hidden');renderOrderMap(id)}catch(e){toast(e.message)}}
async function showSupport(id){
  openGuide('support');await chat(`查询订单 ${id} 的物流状态`,id);
}
function showOrderReview(id){$('#modal').classList.remove('hidden');$('#modal-content').innerHTML=`<h2>评价订单</h2><form id=\"order-review-form\" class=\"form-grid\"><label>评分<select name=\"score\"><option value=\"5\">★★★★★</option><option value=\"4\">★★★★</option><option value=\"3\">★★★</option><option value=\"2\">★★</option><option value=\"1\">★</option></select></label><label>评价内容<textarea name=\"content\" required minlength=\"2\" maxlength=\"1000\" placeholder=\"分享你的使用体验\"></textarea></label><div class=\"form-actions\"><button type=\"button\" class=\"outline-btn\" id=\"review-cancel\">取消</button><button class=\"primary-btn\">提交评价</button></div></form>`;$('#review-cancel').onclick=()=>$('#modal').classList.add('hidden');$('#order-review-form').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));data.score=Number(data.score);try{await api(`/store/orders/${id}/review`,{method:'POST',body:JSON.stringify(data)});$('#modal').classList.add('hidden');toast('感谢你的评价');loadOrders()}catch(err){toast(err.message)}}}
function showReturn(id){$('#modal').classList.remove('hidden');$('#modal-content').innerHTML=`<h2>申请整单退货</h2><p style="color:var(--muted);font-size:13px">支持签收后 7 天内申请，商家审核后会在此显示进度。</p><form id="return-form" class="form-grid"><label>退货原因<textarea name="reason" required minlength="2" maxlength="300" placeholder="请描述商品问题或退货原因"></textarea></label><div class="form-actions"><button type="button" class="outline-btn" id="return-cancel">取消</button><button class="primary-btn">提交申请</button></div></form>`;$('#return-cancel').onclick=()=>$('#modal').classList.add('hidden');$('#return-form').onsubmit=async e=>{e.preventDefault();const reason=new FormData(e.target).get('reason');try{const r=await api(`/store/orders/${id}/returns`,{method:'POST',body:JSON.stringify({email:state.user.email,reason})});$('#modal').classList.add('hidden');toast(r.data.message);loadOrders()}catch(err){toast(err.message)}}}
function showReturnReview(id,version){$('#modal').classList.remove('hidden');$('#modal-content').innerHTML=`<h2>审核退货申请</h2><form id="return-review-form" class="form-grid"><label>审核决定<select name="decision"><option value="APPROVED">通过</option><option value="REJECTED">拒绝</option></select></label><label>审核说明<textarea name="note" required minlength="2" maxlength="300" placeholder="说明审核依据"></textarea></label><div class="form-actions"><button type="button" class="outline-btn" id="review-cancel">取消</button><button class="primary-btn">提交审核</button></div></form>`;$('#review-cancel').onclick=()=>$('#modal').classList.add('hidden');$('#return-review-form').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));try{await api(`/merchant/returns/${id}/review`,{method:'PATCH',body:JSON.stringify({...data,expected_version:version})});$('#modal').classList.add('hidden');toast('退货审核已更新');loadMerchant()}catch(err){toast(err.message)}}}
function showReturnRefund(id,version){$('#modal').classList.remove('hidden');$('#modal-content').innerHTML=`<h2>确认模拟退款</h2><p style="color:var(--muted);font-size:13px">退款金额按订单原支付金额处理；勾选库存回补后，订单商品会恢复到可售库存。</p><form id="return-refund-form" class="form-grid"><label><input type="checkbox" name="restock" value="true" checked> 退款后回补库存</label><label>处理说明<textarea name="note" required minlength="2" maxlength="300" placeholder="填写退款处理说明"></textarea></label><div class="form-actions"><button type="button" class="outline-btn" id="refund-cancel">取消</button><button class="primary-btn">确认退款</button></div></form>`;$('#refund-cancel').onclick=()=>$('#modal').classList.add('hidden');$('#return-refund-form').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));try{await api(`/merchant/returns/${id}/refund`,{method:'POST',body:JSON.stringify({...data,restock:data.restock==='true',expected_version:version})});$('#modal').classList.add('hidden');toast('模拟退款已完成');loadMerchant()}catch(err){toast(err.message)}}}
function replyReview(trigger){
  $('#review-reply-row')?.remove();
  const row=trigger.closest('tr');
  const editor=row.parentElement.insertRow(row.sectionRowIndex+1);
  editor.id='review-reply-row';
  editor.innerHTML=`<td colspan="${row.cells.length}"><form id="review-reply-form" class="form-grid"><label>回复内容<textarea name="content" required minlength="2" maxlength="1000" placeholder="回复用户的购物体验"></textarea></label><div class="form-actions"><button type="button" class="outline-btn" id="reply-cancel">取消</button><button class="primary-btn">发布回复</button></div></form></td>`;
  $('#reply-cancel').onclick=()=>{editor.remove();trigger.focus()};
  $('textarea',editor).focus();
  $('#review-reply-form').onsubmit=async e=>{e.preventDefault();try{await api(`/merchant/reviews/${trigger.dataset.reviewReply}/reply`,{method:'POST',body:JSON.stringify({content:new FormData(e.target).get('content')})});editor.remove();toast('评价回复已发布');await loadMerchant();$(`[data-review-detail="${trigger.dataset.reviewReply}"]`)?.focus()}catch(err){toast(err.message)}};
}
function localDateTimeValue(value){
  const date=new Date(value),pad=number=>String(number).padStart(2,'0');
  return `${date.getFullYear()}-${pad(date.getMonth()+1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}
async function showShipmentEventEdit(orderId,event){
  $('#modal').classList.remove('hidden');
  $('#modal-content').innerHTML=`<h2>编辑物流节点</h2><p class="form-note">包裹送达收货地址前，所有物流节点都可以修改；节点时间需晚于上一节点、早于下一节点。</p><form id="shipment-event-form" class="form-grid"><label>${event.status==='COMPLETED'?'送达地点':'所在地点'}<input name="location" ${event.title.includes('：')?'required':''} minlength="2" maxlength="80" value="${escapeHtml(event.title.split('：').slice(1).join('：'))}"></label><label>节点时间<input name="occurred_at" type="datetime-local" step="1" required value="${localDateTimeValue(event.created_at)}"></label><label>节点说明<textarea name="detail" maxlength="240">${escapeHtml(event.detail||'')}</textarea></label><div class="form-actions"><button type="button" class="outline-btn" id="shipment-event-cancel">取消</button><button class="primary-btn">保存节点</button></div></form>`;
  $('#shipment-event-cancel').onclick=()=>$('#modal').classList.add('hidden');
  $('#shipment-event-form').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));if(!data.location.trim())delete data.location;if(data.occurred_at===localDateTimeValue(event.created_at))delete data.occurred_at;else data.occurred_at=new Date(data.occurred_at).toISOString();try{await api(`/merchant/orders/${encodeURIComponent(orderId)}/shipment-events/${event.id}`,{method:'PATCH',body:JSON.stringify(data)});toast('物流节点已更新');showMerchantOrder(orderId)}catch(error){toast(error.message)}};
}
async function showMerchantOrder(id){
  try{
    const r=await api(`/merchant/orders/${encodeURIComponent(id)}`),o=r.data,s=o.shipment||{},shipmentLocked=o.status==='COMPLETED'||o.status==='REFUNDED';
    $('#modal-content').innerHTML=`<h2>订单 ${escapeHtml(o.id)}</h2><p class="form-note">${escapeHtml(o.customer_name)} · ${escapeHtml(o.email)} · ${escapeHtml(o.address)}</p><p class="merchant-order-items">${o.items.map(item=>`<span data-user-content>${escapeHtml(item.product.title)} × ${item.quantity} · ${money(item.line_total,o.currency)}</span>`).join('<br>')}</p><div class="merchant-shipment-summary"><span class="status-chip ${o.status==='COMPLETED'?'green':o.status==='SHIPPED'?'blue':'orange'}">${statusLabel(o.status)}</span><small>统一发货地址：上海市浦东新区世纪大道1号</small>${shipmentLocked?'<small>订单已送达，物流信息已锁定</small>':''}</div><form id="shipment-info-form" class="form-grid">${carrierOptions()}<label>承运商<input name="carrier" maxlength="80" list="carrier-options" value="${escapeHtml(s.carrier)}" placeholder="如：顺丰国际" ${o.status==='SHIPPED'?'required':''} ${shipmentLocked?'disabled':''}></label><label>运单号<input name="tracking_number" maxlength="120" value="${escapeHtml(s.tracking_number)}" placeholder="填写物流单号" ${o.status==='SHIPPED'?'required':''} ${shipmentLocked?'disabled':''}></label><div class="form-actions"><button type="button" class="outline-btn" id="merchant-order-close">关闭</button><button class="primary-btn" ${shipmentLocked?'disabled':''}>保存物流信息</button></div></form><h3>物流时间线</h3><div class="timeline">${o.timeline.map(x=>`<div class="timeline-item"><div><b>${escapeHtml(x.title)}</b><small>${escapeHtml(x.detail)}<br>${new Date(x.created_at).toLocaleString()}</small></div>${o.status!=='COMPLETED'&&o.status!=='REFUNDED'&&x.status!=='PAID'?`<button class="timeline-edit" data-edit-shipment="${x.id}">编辑</button>`:''}</div>`).join('')}</div>`;
    $('#merchant-order-close').onclick=()=>$('#modal').classList.add('hidden');$$('[data-edit-shipment]').forEach(button=>button.onclick=()=>showShipmentEventEdit(id,o.timeline.find(event=>String(event.id)===button.dataset.editShipment)));
    $('#shipment-info-form').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));try{await api(`/merchant/orders/${encodeURIComponent(id)}/shipment`,{method:'PATCH',body:JSON.stringify(data)});toast('物流信息已保存');$('#modal').classList.add('hidden');loadMerchant()}catch(error){toast(error.message)}};
    $('#modal').classList.remove('hidden');
  }catch(error){toast(error.message)}
}
function renderListingDrafts(drafts=state.listingDrafts){
  state.listingDrafts=drafts;
  state.listingDraftId??=drafts[0]?.id||null;
  const box=$('#listing-result');
  if(!box)return;
  box.classList.toggle('hidden',!drafts.length);
  box.innerHTML=drafts.map(draft=>`<article class="listing-draft-card" data-draft-id="${escapeHtml(draft.id)}"><div class="listing-draft-head"><div><b data-user-content>${escapeHtml(draft.title)}</b><small>${escapeHtml(t(draft.category))} · ${money(draft.price_cny,'CNY')} · ${t('库存')} ${draft.stock}</small></div><span class="status-chip ${draft.status==='APPROVED'?'green':'orange'}">${t(draft.status==='APPROVED'?'已发布':'待审核')}</span></div>
    <p class="form-note">${t(draft.generation_source==='qwen'?'模型生成，发布前请核对三语文案。':draft.generation_source==='local_fallback'?'本地基础草稿，请补全并核对翻译。':'历史草稿，请核对并补全文案。')}</p>
    ${draft.images?.length?`<div class="listing-draft-images">${draft.images.map(image=>`<img src="${escapeHtml(image)}" alt="${escapeHtml(draft.title)}">`).join('')}</div>`:''}
    <form data-draft-copy="${escapeHtml(draft.id)}" class="form-grid"><div class="draft-languages"><fieldset><legend>CN</legend><b data-user-content>${escapeHtml(draft.title)}</b><label>商品描述<textarea name="description" required minlength="10" maxlength="2000" ${draft.status==='APPROVED'?'readonly':''}>${escapeHtml(draft.description)}</textarea></label></fieldset>
    ${['en','ja'].map(lang=>`<fieldset><legend>${lang.toUpperCase()}</legend><label>${t(lang==='en'?'英文标题':'日文标题')}<input name="title_${lang}" required maxlength="120" value="${escapeHtml(draft.translations?.[lang]||'')}" ${draft.status==='APPROVED'?'readonly':''}></label>
      <label>${t(lang==='en'?'英文描述':'日文描述')}<textarea name="description_${lang}" required minlength="10" maxlength="2000" ${draft.status==='APPROVED'?'readonly':''}>${escapeHtml(draft.description_translations?.[lang]||'')}</textarea></label></fieldset>`).join('')}</div>
    ${draft.status==='PENDING_REVIEW'?'<div class="form-actions"><button class="primary-btn">审核通过并发布</button></div>':''}</form></article>`).join('');
  $$('[data-draft-copy]',box).forEach(form=>form.onsubmit=async event=>{
    event.preventDefault();
    const fields=Object.fromEntries(new FormData(form)),button=$('button',form);
    button.disabled=true;
    try{
      const {data}=await api(`/merchant/listing-drafts/${encodeURIComponent(form.dataset.draftCopy)}/approve`,{method:'POST',body:JSON.stringify({
        description:fields.description,translations:{en:fields.title_en,ja:fields.title_ja},
        description_translations:{en:fields.description_en,ja:fields.description_ja}})});
      state.listingDraftId=data.id;
      state.listingDrafts=state.listingDrafts.map(draft=>draft.id===data.id?{...draft,status:data.status}:draft);
      setListingEntry(false);syncListingStep();toast('商品已发布');await loadMerchant();
    }catch(error){toast(error.message);button.disabled=false}
  });
}
function syncListingStep(){
  if(!state.listingDrafts)return;
  const entry=$('#listing-entry'),draft=state.listingDrafts.find(item=>item.id===state.listingDraftId);
  if(!draft&&!entry.hidden&&!$('#listing-form')){showListing();return}
  if(entry.hidden&&draft)setListingStep(draft.status==='APPROVED'?3:2,draft);
  else setListingStep(1);
}
async function loadMerchant(){
  if(state.user?.role!=='merchant')return;
  try{
    const request=++state.merchantRequest;
    const [d,o,a,runs,returns,products,recommendationStats,agentStats,reviews,drafts,langfuseOverview]=await Promise.all([
      api('/merchant/dashboard'),api('/merchant/orders'),api('/merchant/analytics/overview'),api('/merchant/agent-runs?limit=50'),
      api('/merchant/returns'),api('/merchant/products'),api('/merchant/analytics/recommendations'),
      api('/merchant/analytics/agents'),api('/merchant/reviews'),api('/merchant/listing-drafts'),api('/merchant/langfuse/overview')]);
    if(request!==state.merchantRequest)return;
    state.merchantProducts=products.data;renderProductData();renderListingDrafts(drafts.data);
    if(state.merchantPage==='listing')syncListingStep();
    await loadCatalogProducts();if(request!==state.merchantRequest)return;
    $('#merchant-kpis').innerHTML=[['商品总数',d.data.products,'package','件'],['累计销售',money(d.data.sales,'CNY'),'chart-no-axes-combined',''],
      ['订单总数',d.data.orders,'clipboard-list','笔'],['待处理',d.data.pending,'clock-3','笔'],['收藏用户',d.data.favorite_users,'heart','人']]
      .map(([label,value,icon,unit])=>`<div class="kpi"><i data-lucide="${icon}"></i><small>${t(label)}</small><strong>${value}${t(unit)}</strong></div>`).join('');
    renderMerchantTable('merchant-orders',['订单号','用户','订单总额','状态','物流信息','操作'],o.data.map(x=>({
      search:`${x.id} ${x.customer_name} ${x.shipment.tracking_number}`,status:x.status,date:localDateTimeValue(x.created_at).slice(0,10),
      cells:[`<b>${escapeHtml(x.id)}</b><small>${detailDate(x.created_at)}</small>`,
        `<span data-user-content>${escapeHtml(x.customer_name)}</span><small>${x.region}</small>`,money(x.total,x.currency),
        `<span class="status-chip ${x.status==='COMPLETED'?'green':x.status==='SHIPPED'?'blue':x.status==='PAID'?'orange':'gray'}">${t(statusLabel(x.status))}</span>`,
        x.shipment.carrier||x.shipment.tracking_number?`<span data-user-content>${escapeHtml(x.shipment.carrier||t('未填写承运商'))} · ${escapeHtml(x.shipment.tracking_number||t('未填写运单号'))}</span>`:'<span>尚未填写</span>',
        `<div class="record-actions"><button data-order-detail="${x.id}">查看详情</button>${x.status==='PAID'?`<button data-ship="${x.id}">标记发货 →</button>`:x.status==='SHIPPED'?`<button data-shipment="${x.id}">更新物流节点</button>`:''}</div>`]
    })));
    $$('[data-order-detail]').forEach(b=>b.onclick=()=>showMerchantOrder(b.dataset.orderDetail));
    $$('[data-ship]').forEach(b=>b.onclick=()=>shipOrder(b.dataset.ship));
    $$('[data-shipment]').forEach(b=>b.onclick=()=>advanceShipment(b.dataset.shipment));
    const max=Math.max(...a.data.regions.map(x=>x.views),1);
    $('#analytics').innerHTML=a.data.regions.map(x=>`<div class="region-row" data-region="${x.region}"><b>${x.region}</b><div><div class="bar"><i style="width:${x.views/max*100}%"></i></div><span>${x.views} ${t('次浏览')}</span></div><strong>${x.orders} ${t('单')}</strong></div>`).join('');
    renderMerchantTable('merchant-reviews',['商品','用户','评分','评价内容','操作'],reviews.data.map(x=>{
      const products=x.items.map(item=>item.product.title).join('、');
      return {search:`${products} ${x.display_name} ${x.content}`,status:String(x.score),cells:[
        `<b data-user-content>${escapeHtml(products)}</b><small>${escapeHtml(x.order_id)}</small>`,`<span data-user-content>${escapeHtml(x.display_name)}</span><small>${detailDate(x.created_at)}</small>`,
        `<span class="rating-stars" aria-label="${x.score}/5">${'★'.repeat(x.score)}<span>${'☆'.repeat(5-x.score)}</span></span>`,
        `<span data-user-content>${escapeHtml(x.content)}</span>${x.reply?`<small class="review-reply">${t('商家回复')}：${escapeHtml(x.reply)}</small>`:''}`,
        `<div class="record-actions"><button data-review-detail="${x.order_id}">查看详情</button>${x.reply?'':`<button data-review-reply="${x.order_id}">回复</button>`}</div>`]};
    }));
    $$('[data-review-reply]').forEach(b=>b.onclick=()=>replyReview(b));
    $$('[data-review-detail]').forEach(b=>b.onclick=()=>showReviewDetail(reviews.data.find(x=>x.order_id===b.dataset.reviewDetail)));
    renderMerchantTable('merchant-returns',['售后单号','用户','退货原因','状态','操作'],returns.data.map(x=>({
      search:`${x.id} ${x.order_id} ${x.customer_name} ${x.items.map(item=>item.product.title).join(' ')}`,status:x.status,
      cells:[`<b>${x.id}</b><small>${x.order_id} · ${detailDate(x.created_at)}</small>`,`<span data-user-content>${escapeHtml(x.customer_name)}</span>`,`<span data-user-content>${escapeHtml(x.reason)}</span>`,
        `<span class="status-chip ${x.status==='REFUNDED'?'green':x.status==='REJECTED'?'gray':'orange'}">${t(returnStatusLabel(x.status))}</span>`,
        `<div class="record-actions"><button data-return-detail="${x.id}">查看详情</button>${x.status==='REQUESTED'?`<button data-return-review="${x.id}" data-version="${x.version}">审核</button>`:''}
        ${x.status==='APPROVED'?`<button data-return-refund="${x.id}" data-version="${x.version}">退款</button>`:''}</div>`]
    })));
    $$('[data-return-detail]').forEach(b=>b.onclick=()=>showReturnDetail(returns.data.find(x=>x.id===b.dataset.returnDetail)));
    $$('[data-return-review]').forEach(b=>b.onclick=()=>showReturnReview(b.dataset.returnReview,Number(b.dataset.version)));
    $$('[data-return-refund]').forEach(b=>b.onclick=()=>showReturnRefund(b.dataset.returnRefund,Number(b.dataset.version)));
    renderMerchantTable('agent-runs',['运行编号','Agent','处理耗时','总 Token','操作'],runs.data.map(x=>({
      search:x.id,cells:[`<b>${escapeHtml(x.id)}</b><small>${detailDate(x.created_at)}</small>`,
        `<b>${runType(x.agent_type)}</b><small>${usageSource(x.usage)}</small>`,x.latency_ms==null?t('未记录'):x.latency_ms+' ms',
        x.usage?.total_tokens??t('未记录'),`<div class="record-actions"><button data-run-detail="${x.id}">查看详情</button></div>`]
    })));
    $$('[data-run-detail]').forEach(b=>b.onclick=()=>showAgentRun(b.dataset.runDetail));
    const rs=recommendationStats.data,as=agentStats.data,monitor=as.monitoring;
    const telemetryLabel={configured:'Langfuse 已配置',unconfigured:'Langfuse 待配置',disabled:'Langfuse 未启用'}[as.langfuse.state];
    $('#agent-metrics').innerHTML=`<div class="telemetry-ribbon">${[
      ['Agent 运行',as.total,'activity'],['平均耗时',monitor.avg_latency_ms==null?t('未记录'):monitor.avg_latency_ms+' ms','timer'],
      ['P95 耗时',monitor.p95_latency_ms==null?t('未记录'):monitor.p95_latency_ms+' ms','gauge'],
      ['已报告 Token',monitor.reported_total_tokens??t('未记录'),'layers'],['Langfuse',t(telemetryLabel),'radio'],
      ['反馈评分',as.feedback_count?as.avg_score:t('暂无'),'star'],
    ].map(([label,value,icon])=>`<div class="kpi"><i data-lucide="${icon}"></i><small>${t(label)}</small><strong>${value}</strong></div>`).join('')}</div>
      <div class="metric-strip"><span>${t('推荐样本')} <b>${rs.samples}</b></span><span>${t('加购率')} <b>${rs.cart_add_rate}%</b></span><span>${t('购买率')} <b>${rs.purchase_rate}%</b></span><span>${t('平均置信度')} <b>${Math.round(as.avg_confidence*100)}%</b></span><span>${t('有帮助率')} <b>${as.feedback_count?as.helpful_rate+'%':t('暂无')}</b></span><span>${t('模型调用失败')} <b>${monitor.model_failures} / ${monitor.model_calls}</b></span><span>${t('本地兜底次数')} <b>${monitor.fallback_count}</b></span><span>${t('用量未知运行')} <b>${monitor.unknown_usage_runs||0}</b></span><span>${t(as.langfuse.capture_content?'正文采集已开启':'正文采集已关闭')}</span></div>`;
    renderLangfuseLifecycle(langfuseOverview.data);
    lucide.createIcons();
  }catch(error){toast(error.message)}
}
function renderLangfuseLifecycle(lf){
  const host=$('#langfuse-lifecycle');
  if(!host||!lf)return;
  const p=lf.pillars||{};
  const stages=[
    ['Trace','ONLINE',`${p.trace?.traced_runs??0}/${p.trace?.total_runs??0} traces · ${p.trace?.managed_prompts??0} prompts`,p.trace?.ready],
    ['Monitor','ONLINE',`${p.monitor?.feedback_count??0} ${t('反馈')} · ${t(p.monitor?.capture_content?'正文开启':'正文关闭')}`,p.monitor?.ready],
    ['Build datasets','OFFLINE',`${p.datasets?.dataset_count??0} ${t('数据集')} · ${p.datasets?.item_count??0} ${t('用例')}`,p.datasets?.ready],
    ['Experiment','OFFLINE',`${p.experiment?.experiment_count??0} ${t('次实验')}${p.experiment?.latest_pass_rate!=null?` · ${Math.round(p.experiment.latest_pass_rate*100)}%`:''}`,p.experiment?.ready],
    ['Evaluate','OFFLINE',`${p.evaluate?.pending_annotations??0} ${t('待标注')} · ${p.evaluate?.deployments??0} ${t('次发布')}`,p.evaluate?.ready],
  ];
  const datasetOptions=(lf.datasets?.length?lf.datasets:[
    {name:'atlascart-shopping-guide-tests'},{name:'atlascart-customer-service-tests'},{name:'atlascart-product-listing-tests'}
  ]).map(ds=>`<option value="${escapeHtml(ds.name)}">${escapeHtml(ds.name)}</option>`).join('');
  const promptKeyFor=agent=>agent==='product_listing'?'product_listing':'shopping_guide';
  host.innerHTML=`
    <div class="lf-header">
      <div><h3>${t('Langfuse 全生命周期闭环')}</h3><p class="form-note">${t('在线追踪与监控 → 离线构建数据集 → 变体实验 → 评估标注 → 质量门禁发布')}</p></div>
      <div class="lf-actions">
        <button class="outline-btn" id="lf-sync-prompts">${t('同步 Prompts')}</button>
        <button class="outline-btn" id="lf-sync-datasets">${t('同步测试数据集')}</button>
      </div>
    </div>
    <div class="lf-stages">${stages.map(([name,mode,detail,ready])=>`
      <div class="lf-stage ${ready?'ready':''}">
        <span class="lf-badge ${mode==='ONLINE'?'online':'offline'}">${mode}</span>
        <strong>${escapeHtml(name)}</strong>
        <small>${escapeHtml(detail)}</small>
      </div>`).join('')}
    </div>
    <form id="lf-exp-form" class="lf-exp-form">
      <label>${t('数据集')}<select name="dataset_name">${datasetOptions}</select></label>
      <label>${t('Prompt 变体')}<select name="prompt_label"><option value="production">production</option><option value="concise">concise</option><option value="strict_guardrail">strict_guardrail</option></select></label>
      <label>${t('模型变体')}<select name="model_variant"><option value="deterministic-http">deterministic-http</option><option value="qwen-plus">qwen-plus</option><option value="no_llm">no_llm</option></select></label>
      <label>${t('代码变体')}<select name="code_variant"><option value="standard">standard</option><option value="rules_only">rules_only</option></select></label>
      <button class="primary-btn" type="submit" id="lf-run-exp">${t('运行离线实验')}</button>
    </form>
    <div class="lf-grid">
      <div class="lf-card">
        <div class="lf-card-head"><h4>${t('离线实验与质量门禁发布')}</h4>${(lf.experiments||[]).length>=2?`<button class="outline-btn" id="lf-compare-exp">${t('对比最近两次')}</button>`:''}</div>
        ${(lf.experiments||[]).length?`<div class="lf-list">${lf.experiments.slice(0,6).map(exp=>`
          <div class="lf-row">
            <div><b>${escapeHtml(exp.run_name)}</b><small>${escapeHtml(exp.dataset_name)} · ${escapeHtml(exp.prompt_label)} / ${escapeHtml(exp.model_variant)} / ${escapeHtml(exp.code_variant)}</small></div>
            <div class="lf-row-right">
              <span class="status-chip ${exp.pass_rate>=0.9?'green':'orange'}">${Math.round(exp.pass_rate*100)}% (${exp.pass_count}/${exp.item_count})</span>
              ${exp.agent_type!=='customer_service'?`<button class="outline-btn" data-lf-promote="${escapeHtml(exp.id)}" data-lf-prompt="${promptKeyFor(exp.agent_type)}" data-lf-label="${escapeHtml(exp.prompt_label)}">${t('发布生产')}</button>`:''}
            </div>
          </div>`).join('')}</div>`:`<p class="form-note">${t('尚未运行离线实验，请先同步数据集并启动实验。')}</p>`}
      </div>
      <div class="lf-card">
        <div class="lf-card-head"><h4>${t('人工标注队列（Annotation）')}</h4><small>${p.evaluate?.pending_annotations??0} ${t('待标注')}</small></div>
        ${(lf.annotations||[]).length?`<div class="lf-list">${lf.annotations.slice(0,6).map(ann=>`
          <div class="lf-row">
            <div><b>${escapeHtml(ann.id)} · ${runType(ann.agent_type)}</b><small data-user-content>${escapeHtml(ann.reason||ann.input_summary)}</small></div>
            <div class="lf-row-right">
              <span class="status-chip ${ann.status==='COMPLETED'?'green':'orange'}">${ann.status==='COMPLETED'?`${ann.quality_score}/5 · ${ann.verdict}`:t('待标注')}</span>
              ${ann.status==='PENDING'?`<button class="outline-btn" data-lf-annotate="${escapeHtml(ann.id)}">${t('人工标注')}</button>`:''}
            </div>
          </div>`).join('')}</div>`:`<p class="form-note">${t('暂无待标注记录。实验失败项或差评运行会自动进入队列。')}</p>`}
      </div>
    </div>`;
  $('#lf-sync-prompts').onclick=async e=>{
    e.target.disabled=true;
    try{const res=await api('/merchant/langfuse/prompts/sync',{method:'POST'});toast(`${t('已同步 Prompts')}: ${res.data.prompts.length}`);await loadMerchant()}
    catch(err){toast(err.message);e.target.disabled=false}
  };
  $('#lf-sync-datasets').onclick=async e=>{
    e.target.disabled=true;
    try{const res=await api('/merchant/langfuse/datasets/sync',{method:'POST',body:JSON.stringify({include_full_shopping:false})});toast(`${t('已同步数据集')}: ${res.data.datasets.length}`);await loadMerchant()}
    catch(err){toast(err.message);e.target.disabled=false}
  };
  $('#lf-exp-form').onsubmit=async e=>{
    e.preventDefault();
    const btn=$('#lf-run-exp');btn.disabled=true;
    const payload=Object.fromEntries(new FormData(e.target));
    try{
      const res=await api('/merchant/langfuse/experiments/run',{method:'POST',body:JSON.stringify(payload)});
      toast(`${t('实验完成')}: ${Math.round(res.data.pass_rate*100)}% (${res.data.pass_count}/${res.data.item_count})`);
      await loadMerchant();
    }catch(err){toast(err.message);btn.disabled=false}
  };
  const compareBtn=$('#lf-compare-exp');
  if(compareBtn){
    compareBtn.onclick=async ()=>{
      const [cand,base]=lf.experiments;
      try{
        const res=await api(`/merchant/langfuse/experiments/compare?baseline_id=${encodeURIComponent(base.id)}&candidate_id=${encodeURIComponent(cand.id)}`);
        const d=res.data;
        showRecordDetail('实验对比报告',detailFields([
          ['基线实验',`${d.baseline.run_name} (${Math.round(d.baseline.pass_rate*100)}%)`],
          ['候选实验',`${d.candidate.run_name} (${Math.round(d.candidate.pass_rate*100)}%)`],
          ['通过率变化',`${d.pass_rate_delta>=0?'+':''}${Math.round(d.pass_rate_delta*1000)/10}%`],
          ['平均耗时变化',d.latency_delta_ms==null?t('未记录'):`${d.latency_delta_ms>=0?'+':''}${d.latency_delta_ms} ms`],
          ['改进用例',d.improved_items.join(', ')||t('无')],
          ['退化用例',d.regressed_items.join(', ')||t('无')],
          ['决策建议',d.recommendation==='promote'?t('通过门禁，可发布生产'):t('存在退化，建议继续迭代')],
        ]));
      }catch(err){toast(err.message)}
    };
  }
  $$('[data-lf-promote]',host).forEach(btn=>btn.onclick=async ()=>{
    btn.disabled=true;
    try{
      const res=await api(`/merchant/langfuse/prompts/${encodeURIComponent(btn.dataset.lfPrompt)}/promote`,{
        method:'POST',body:JSON.stringify({source_label:btn.dataset.lfLabel,experiment_id:btn.dataset.lfPromote,min_pass_rate:0.9})
      });
      toast(`${t('已发布到生产')}: ${res.data.langfuse_name} (${res.data.status})`);
      await loadMerchant();
    }catch(err){toast(err.message);btn.disabled=false}
  });
  $$('[data-lf-annotate]',host).forEach(btn=>btn.onclick=()=>{
    const ann=(lf.annotations||[]).find(x=>x.id===btn.dataset.lfAnnotate);
    if(!ann)return;
    $('#modal').classList.remove('hidden');
    $('#modal-content').innerHTML=`<h2>${t('人工标注')} · ${escapeHtml(ann.id)}</h2>
      ${detailFields([['Agent',runType(ann.agent_type)],['原因',ann.reason],['输入摘要',ann.input_summary],['输出摘要',ann.output_summary]])}
      <form id="lf-ann-form" class="form-grid">
        <label>${t('质量评分 (1-5)')}<select name="quality_score"><option value="5">5</option><option value="4">4</option><option value="3" selected>3</option><option value="2">2</option><option value="1">1</option></select></label>
        <label>${t('审核结论')}<select name="verdict"><option value="pass">pass</option><option value="needs_fix" selected>needs_fix</option><option value="escalate">escalate</option></select></label>
        <label>${t('标注说明')}<textarea name="comment" rows="3" maxlength="500" placeholder="记录问题类型或改进建议…"></textarea></label>
        ${ann.run_id?`<label class="checkbox-inline"><input type="checkbox" name="promote_to_dataset" value="true"> ${t('同步加入回归数据集')}</label>`:''}
        <div class="form-actions"><button type="button" class="outline-btn" id="lf-ann-cancel">${t('取消')}</button><button class="primary-btn">${t('提交标注并同步 Langfuse')}</button></div>
      </form>`;
    $('#lf-ann-cancel').onclick=()=>$('#modal').classList.add('hidden');
    $('#lf-ann-form').onsubmit=async e=>{
      e.preventDefault();
      const fd=new FormData(e.target);
      try{
        await api(`/merchant/langfuse/annotations/${encodeURIComponent(ann.id)}/submit`,{
          method:'POST',body:JSON.stringify({
            quality_score:Number(fd.get('quality_score')),
            verdict:fd.get('verdict'),
            comment:fd.get('comment')||'',
            promote_to_dataset:fd.get('promote_to_dataset')==='true',
          })
        });
        $('#modal').classList.add('hidden');
        toast(t('人工标注已提交并同步'));
        await loadMerchant();
      }catch(err){toast(err.message)}
    };
  });
}
const CARRIERS=['顺丰国际','EMS 国际','中通国际','圆通国际','京东物流','菜鸟无忧物流','DHL Express','FedEx','UPS','日本邮政'];
function carrierOptions(){return `<datalist id="carrier-options">${CARRIERS.map(name=>`<option value="${name}"></option>`).join('')}</datalist>`}
async function shipOrder(id){
  try{
    const s=(await api(`/merchant/orders/${encodeURIComponent(id)}`)).data.shipment||{};
    $('#modal').classList.remove('hidden');
    $('#modal-content').innerHTML=`<h2>标记发货</h2><p class="form-note">订单 ${escapeHtml(id)} · 发货后买家可在物流详情中看到物流公司和物流单号，送达前仍可修改。</p><form id="ship-order-form" class="form-grid">${carrierOptions()}<label>物流公司<input name="carrier" required maxlength="80" list="carrier-options" value="${escapeHtml(s.carrier||'')}" placeholder="如：顺丰国际"></label><label>物流单号<input name="tracking_number" required maxlength="120" value="${escapeHtml(s.tracking_number||'')}" placeholder="填写物流单号"></label><div class="form-actions"><button type="button" class="outline-btn" id="ship-order-cancel">取消</button><button class="primary-btn">确认发货</button></div></form>`;
    $('#ship-order-cancel').onclick=()=>$('#modal').classList.add('hidden');
    $('#ship-order-form').onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target));if(!data.carrier.trim()||!data.tracking_number.trim())return toast('请填写物流公司和物流单号');try{await api(`/merchant/orders/${encodeURIComponent(id)}/status`,{method:'PATCH',body:JSON.stringify({status:'SHIPPED',carrier:data.carrier,tracking_number:data.tracking_number})});$('#modal').classList.add('hidden');toast('订单已发货，物流信息已保存');loadMerchant()}catch(error){toast(error.message)}};
  }catch(e){toast(e.message)}
}
async function advanceShipment(id){const location=window.prompt('物流到达地点（如：东京分拨中心）');if(!location?.trim())return;const complete=window.confirm('如果已送达收货地址，请选择“确定”；否则选择“取消”记录运输节点。');const detail=window.prompt('节点说明（可选）')||'';try{await api(`/merchant/orders/${id}/shipment-events`,{method:'POST',body:JSON.stringify({status:complete?'COMPLETED':'SHIPPED',location:location.trim(),detail})});toast(complete?'已确认送达':'物流节点已更新');loadMerchant()}catch(e){toast(e.message)}}
function setListingStep(step,draft){
  $$('.listing-flow .flow-step').forEach((item,index)=>{
    item.classList.toggle('active',index===step-1);item.classList.toggle('done',index<step-1);
    if(index===step-1)item.setAttribute('aria-current','step');else item.removeAttribute('aria-current');
  });
  const current=$('#listing-current-draft');
  current.hidden=!draft;
  current.textContent=draft?`${draft.title} · ${draft.id}`:'';
}
function setListingEntry(open){
  $('#listing-entry').hidden=!open;
  $('#open-listing').setAttribute('aria-expanded',String(open));
}
function showListing(focus=false){
  setListingEntry(true);
  setListingStep(1);
  if($('#listing-form')){if(focus)$('#listing-form [name="title"]').focus();return}
  $('#listing-entry').innerHTML=`<form id="listing-form" class="form-grid"><div class="listing-upload">${imagePickerMarkup()}</div><label>商品名称<input name="title" required></label><label>商品描述<textarea name="description" minlength="10" maxlength="2000"></textarea></label><label>商品类目<select name="category">${CATEGORY_OPTIONS.map(category => `<option value="${escapeHtml(category)}" ${category==='旅行装备'?'selected':''}>${escapeHtml(category)}</option>`).join('')}</select></label><label>价格（分）<input type="number" name="price_cny" min="1" required></label><label>库存<input type="number" name="stock" min="0" required></label><label>图片地址（每行一张，发布至少三张）<textarea name="image_urls" rows="2" placeholder="https://..."></textarea></label><div class="form-actions"><button type="button" class="outline-btn" id="listing-cancel">取消</button><button class="primary-btn">生成草稿</button></div></form>`;
  bindImagePicker($('#listing-form'));
  const cancel=$('#listing-cancel');
  cancel.onclick=()=>{
    $('#listing-entry').replaceChildren();setListingEntry(false);syncListingStep();$('#open-listing').focus();
  };
  if(focus)$('#listing-form [name="title"]').focus();
  $('#listing-form').onsubmit=async e=>{
    e.preventDefault();
    const submit=$('.primary-btn',e.target);if(submit.disabled)return;submit.disabled=true;cancel.disabled=true;
    const data=Object.fromEntries(new FormData(e.target));
    data.price_cny=Number(data.price_cny);data.stock=Number(data.stock);
    try{
      data.images=data.image_urls.split('\n').map(x=>x.trim()).filter(Boolean).concat(await Promise.all([...e.target.image_files.files].map(uploadImage)));
      const {data:draft}=await api('/merchant/listing-drafts/generate',{method:'POST',body:JSON.stringify(data)});
      state.listingDraftId=draft.id;
      renderListingDrafts([draft,...(state.listingDrafts||[])]);
      $('#listing-entry').replaceChildren();
      setListingEntry(false);syncListingStep();
      $(`[data-draft-copy="${draft.id}"] textarea`).focus();
      toast('草稿已保存，可继续生成下一件商品');
    }catch(error){toast(error.message)}finally{submit.disabled=false;cancel.disabled=false}
  };
}
function bind(){
  bindCatalog();
  $$('button[data-view]').forEach(b=>b.onclick=()=>b.dataset.view==='merchant'?switchView('merchant'):navigateConsumer(b.dataset.view));
  $('#region-select').onchange=e=>changeMarket(e.target.value);
  $$('[data-market-option]').forEach(b=>b.onclick=()=>{
    if(b.dataset.marketOption===state.region)return;
    $('#region-select').value=b.dataset.marketOption;
    $('#region-select').dispatchEvent(new Event('change'));
  });
  $('#sort-select').onchange=loadProducts;
  $('#in-stock-only').onchange=renderProducts;
  $$('input[name="category"]').forEach(x=>x.onchange=loadProducts);
  $('#clear-filter').onclick=()=>{document.querySelector('input[name="category"][value=""]').checked=true;$('#in-stock-only').checked=false;state.query='';$('#search-input').value='';loadProducts()};
  $('#search-btn').onclick=()=>{state.query=$('#search-input').value;loadProducts()};
  $('#search-input').onkeydown=e=>{if(e.key==='Enter')$('#search-btn').click()};
  $$('.quick-tags button').forEach(b=>b.onclick=()=>{$('#search-input').value=b.dataset.q;state.query=b.dataset.q;loadProducts()});
  $$('.view-toggle button').forEach(b=>b.onclick=()=>{$$('.view-toggle button').forEach(x=>{x.classList.toggle('selected',x===b);x.setAttribute('aria-pressed',String(x===b))});state.layout=b.dataset.layout;renderProducts()});
  $('#open-cart').onclick=()=>showCart();
  $('#open-guide').onclick=()=>openGuide();
  $('#hero-open-guide')?.addEventListener('click',()=>openGuide());
  $('#tip-guide').onclick=()=>openGuide();
  $('#open-support').onclick=()=>openGuide('support');
  $$('[data-chat-channel]').forEach(button=>button.onclick=()=>openGuide(button.dataset.chatChannel));
  $('#chat-suggestions').onclick=e=>{const button=e.target.closest('button');if(button)chat(button.textContent)};
  $('#close-guide').onclick=closeGuide;
  $('#guide-scrim').onclick=closeGuide;
  $('#guide-drawer').onkeydown=event=>{if(event.key==='Escape')closeGuide()};
  $('#chat-form').onsubmit=e=>{e.preventDefault();const i=$('#chat-input');if(i.value.trim()){chat(i.value.trim());i.value=''}};
  $('#login-button').onclick=()=>showAuth('login');$('#register-button').onclick=()=>showAuth('register');
  $('#user-avatar').onclick=showAccount;$('#open-listing').onclick=()=>showListing(true);$('#refresh-merchant').onclick=loadMerchant;
  $('#modal').onclick=e=>{if(e.target.id==='modal')closeProductDetail()};
  window.addEventListener('hashchange',routeAuth);
  window.addEventListener('hashchange',routeProduct);
  window.addEventListener('hashchange',routeConsumer);
  const syncMotion=()=>{
    document.body.dataset.motion=document.hidden?'paused':'running';
    if(document.hidden||motionPreference.matches)$('#cart-count').getAnimations().forEach(animation=>animation.cancel());
  };
  document.addEventListener('visibilitychange',syncMotion);
  motionPreference.addEventListener('change',syncMotion);
  syncMotion();
  selectChatChannel('shopping');
}
window.addEventListener('storage',async event=>{if(event.key==='atlas_token'&&event.newValue!==state.token){setIdentity(event.newValue?{token:event.newValue,user:null}:null,false);await restoreAuth();loadProducts()}});
const startupRoute=location.hash;
bind();bindWorkbench();bindCarousel();bindAuthArt();lucide.createIcons();updateRoleUI();bindLocale();
restoreAuth().then(async()=>{await loadCategoryOptions();loadProducts();if(startupRoute.startsWith('#merchant/')){history.replaceState(null,'',startupRoute);routeWorkbench()}else if(startupRoute.startsWith('#auth/')){history.replaceState(history.state,'',startupRoute);routeAuth()}else{routeProduct();routeConsumer()}});
