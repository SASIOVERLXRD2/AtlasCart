let CATEGORY_OPTIONS = ['女装','男装','鞋靴','箱包','美妆个护','手机数码','家用电器','家居家装','食品生鲜','母婴用品','运动户外','旅行装备','数码配件','户外生活','图书文娱','汽车用品','电脑办公','珠宝配饰','宠物用品','健康护理','日用百货','玩具潮玩','五金工具','鲜花园艺'];
async function loadCategoryOptions(){
  try{
    const result=await api('/catalog/categories');
    CATEGORY_OPTIONS=result.data.flatMap(group=>[group.name,...group.subcategories.map(item=>item.value)]);
    const group=$('.filter-group');
    group.innerHTML='<span>商品分类</span><label><input type="radio" name="category" value="" checked> 全部商品</label>'+result.data.map(item=>`<label><input type="radio" name="category" value="${escapeHtml(item.name)}"> ${escapeHtml(item.name)}</label>`).join('');
    $$('input[name="category"]',group).forEach(input=>input.onchange=loadProducts);
  }catch(error){/* keep the offline fallback */}
}
const uploadImage = async file => { const response = await fetch(`${API}/merchant/media`, { method: 'POST', headers: state.token ? { Authorization: `Bearer ${state.token}` } : {}, body: file }); const body = await response.json().catch(() => ({})); if (!response.ok) throw new Error(apiError(body)); return `${API.replace('/api/v1', '')}${body.data.url}`; };
// Merchant catalog UI. It deliberately talks to the same API as the rest of
// the app, so stale forms receive a clear 409 instead of silently overwriting.
function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
}

function catalogStatus(status) {
  return status === 'ACTIVE' ? '<span class="status-chip green">已上架</span>' : status === 'DELETED' ? '<span class="status-chip gray">已删除</span>' : '<span class="status-chip orange">草稿</span>';
}

function renderCatalog(items = []) {
  const count = items.length;
  const summary = $('#catalog-summary');
  if (summary) summary.textContent = `当前显示 ${count} 件 · 编辑前请确认版本号`;
  const body = $('#catalog-body');
  if (!body) return;
  body.innerHTML = count ? items.map(p => `<tr>
    <td><b>${escapeHtml(p.title)}</b><small>${escapeHtml(p.category)} · v${p.version}</small></td>
    <td>${p.favorite_users||0} 人</td><td>${catalogStatus(p.status)}</td><td>${money(p.price_cny, 'CNY')}</td>
    <td><strong class="${p.low_stock ? 'stock-warn' : ''}">${p.stock}</strong></td>
    <td class="catalog-actions">
      ${p.status === 'DELETED' ? `<button data-catalog-restore="${p.id}" data-version="${p.version}">恢复草稿</button>` : `<button data-catalog-edit="${p.id}">编辑</button><button data-taobao-edit="${p.id}">淘宝对比</button><button data-catalog-status="${p.id}" data-status="${p.status === 'ACTIVE' ? 'DRAFT' : 'ACTIVE'}" data-version="${p.version}">${p.status === 'ACTIVE' ? '下架' : '上架'}</button><button class="danger" data-catalog-delete="${p.id}" data-version="${p.version}">删除</button>`}
    </td></tr>`).join('') : '<tr><td colspan="6" class="catalog-empty">没有符合条件的商品</td></tr>';
  $$('[data-catalog-edit]', body).forEach(button => button.onclick = () => openCatalogForm(items.find(p => p.id === Number(button.dataset.catalogEdit))));
  $$('[data-taobao-edit]', body).forEach(button => button.onclick = () => openTaobaoForm(items.find(p => p.id === Number(button.dataset.taobaoEdit))));
  $$('[data-catalog-status]', body).forEach(button => button.onclick = () => changeCatalogStatus(Number(button.dataset.catalogStatus), button.dataset.status, Number(button.dataset.version)));
  $$('[data-catalog-delete]', body).forEach(button => button.onclick = () => changeCatalogStatus(Number(button.dataset.catalogDelete), 'DELETED', Number(button.dataset.version)));
  $$('[data-catalog-restore]', body).forEach(button => button.onclick = () => changeCatalogStatus(Number(button.dataset.catalogRestore), 'DRAFT', Number(button.dataset.version)));
}

async function openTaobaoForm(product){
  const version=state.identityVersion;
  try{
    const result=await api(`/merchant/products/${product.id}/taobao-comparisons`);
    if(version!==state.identityVersion)return;
    const fields=[['title','淘宝商品标题'],['shop_name','店铺'],['sku','所选规格'],['price_cny','价格（人民币分）'],['price_note','价格条件（券后 / 活动 / 运费）'],['sales_text','页面销量原文'],['source_url','淘宝 / 天猫商品详情链接'],['captured_at','采集时间（带时区）'],['similarity_note','同类型 / 规格相似依据']];
    const now=new Date().toISOString();
    const items=[...result.data];while(items.length<3)items.push({captured_at:now,price_note:'所选规格的页面标价，不含运费'});
    $('#modal').classList.remove('hidden');
    $('#modal-content').innerHTML=`<h2>淘宝对比 · ${escapeHtml(product.title_zh)}</h2><p class="form-note">从淘宝页面核对相似商品的规格和价格，保留销量原文及采集时间。消费者仅展示人民币价格 ±30%、最近七天且销量口径相同的候选。空白条目不保存。</p><form id="taobao-form" class="form-grid">${items.map((item,index)=>`<fieldset data-taobao-item><legend>淘宝商品 ${index+1}</legend>${fields.map(([key,label])=>`<label>${label}<input name="${key}" ${key==='price_cny'?'type="number" min="1"':''} value="${escapeHtml(item[key]??'')}" ${key==='sales_text'?'placeholder="月销1万+ / 已售2000件 / 1000+人付款"':''}></label>`).join('')}</fieldset>`).join('')}<div class="form-actions"><button type="button" class="outline-btn" id="taobao-cancel">取消</button><button class="primary-btn">保存采集记录</button></div></form>`;
    $('#taobao-cancel').onclick=()=>$('#modal').classList.add('hidden');
    $('#taobao-form').onsubmit=async event=>{
      event.preventDefault();
      const entries=$$('[data-taobao-item]',event.target).map(group=>Object.fromEntries($$('input',group).map(input=>[input.name,input.value.trim()])))
        .filter(item=>['title','shop_name','sku','price_cny','sales_text','source_url','similarity_note'].some(key=>item[key]))
        .map(item=>({...item,price_cny:Number(item.price_cny)}));
      try{await api(`/merchant/products/${product.id}/taobao-comparisons`,{method:'PUT',body:JSON.stringify({items:entries})});$('#modal').classList.add('hidden');toast('淘宝采集记录已保存')}catch(error){toast(error.message)}
    };
  }catch(error){if(error.name!=='AbortError')toast(error.message)}
}

async function loadCatalogProducts() {
  if (state.user?.role !== 'merchant') return;
  const request = state.catalogRequest = (state.catalogRequest || 0) + 1;
  const status = $('#catalog-status')?.value || '';
  const q = encodeURIComponent($('#catalog-search')?.value.trim() || '');
  try {
    const result = await api(`/merchant/products?status=${status}&q=${q}`);
    if (request !== state.catalogRequest) return;
    state.catalogProducts = result.data;
    renderCatalog(result.data);
    const counts = result.meta?.counts || {};
    $('#catalog-counts').textContent = `已上架 ${counts.ACTIVE || 0} · 草稿 ${counts.DRAFT || 0} · 回收站 ${counts.DELETED || 0}`;
  } catch (error) { toast(error.message); }
}

function openCatalogForm(product = null) {
  const editing = Boolean(product);
  $('#modal').classList.remove('hidden');
  $('#modal-content').innerHTML = `<h2>${editing ? '编辑商品' : '新增商品'}</h2><p class="form-note">${editing ? `当前版本 v${product.version}，保存时会自动校验并生成新版本。` : '先保存为草稿，再确认信息后上架。价格单位为人民币分。'}</p>
    <form id="catalog-form" class="form-grid"><label>商品标题<input name="title" required minlength="2" maxlength="120" value="${editing ? escapeHtml(product.title_zh) : ''}"></label>
    <label>商品描述<textarea name="description" required minlength="10" maxlength="2000">${editing ? escapeHtml(product.description) : ''}</textarea></label>
    <div class="two-fields"><label>分类<select name="category">${CATEGORY_OPTIONS.map(category => `<option value="${escapeHtml(category)}">${escapeHtml(category)}</option>`).join('')}</select></label><label>价格（分）<input type="number" name="price_cny" min="1" required value="${editing ? product.price_cny : 29900}"></label></div>
    <div class="two-fields"><label>库存<input type="number" name="stock" min="0" max="100000" required value="${editing ? product.stock : 20}"></label><label>标签（逗号分隔）<input name="tags" value="${editing ? escapeHtml(product.tags.join(',')) : ''}"></label></div>
    <label>图片地址（每行一张，上架至少三张）<textarea name="image_urls" rows="3" placeholder="请提供正面、侧面和细节等商品实拍图">${editing ? escapeHtml((product.images || []).join('\n')) : ''}</textarea></label>${imagePickerMarkup()}
    <div class="two-fields"><label>英文标题<input name="en" maxlength="120" value="${editing ? escapeHtml(product.translations.en || '') : ''}"></label><label>日文标题<input name="ja" maxlength="120" value="${editing ? escapeHtml(product.translations.ja || '') : ''}"></label></div>
    <label>英文描述<textarea name="description_en" minlength="10" maxlength="2000">${editing ? escapeHtml(product.description_translations?.en || '') : ''}</textarea></label>
    <label>日文描述<textarea name="description_ja" minlength="10" maxlength="2000">${editing ? escapeHtml(product.description_translations?.ja || '') : ''}</textarea></label>
    <div class="form-actions"><button type="button" class="outline-btn" id="catalog-cancel">取消</button><button class="primary-btn">${editing ? '保存修改' : '保存草稿'}</button></div></form>`;
  const category = $('#catalog-form [name="category"]'); if (editing) category.value = product.category;
  bindImagePicker($('#catalog-form'));
  $('#catalog-cancel').onclick = () => $('#modal').classList.add('hidden');
  $('#catalog-form').onsubmit = async event => {
    event.preventDefault(); const data = Object.fromEntries(new FormData(event.target));
    const submit=$('.primary-btn',event.target);if(submit.disabled)return;submit.disabled=true;
    const translations = {}; if (data.en.trim()) translations.en = data.en.trim(); if (data.ja.trim()) translations.ja = data.ja.trim();
    try {
    const uploaded = await Promise.all([...event.target.image_files.files].map(uploadImage));
    const images = data.image_urls.split('\n').map(x => x.trim()).filter(Boolean).concat(uploaded);
    const description_translations = {};
    for(const lang of ['en','ja'])if(data[`description_${lang}`].trim())description_translations[lang]=data[`description_${lang}`].trim();
    const payload = {title:data.title, description:data.description, category:data.category, price_cny:Number(data.price_cny), stock:Number(data.stock), tags:data.tags.split(',').map(x => x.trim()).filter(Boolean), translations, description_translations, images};
    if (editing && JSON.stringify(images) === JSON.stringify(product.images || [])) delete payload.images;
    if (editing) payload.expected_version = product.version;
    await api(editing ? `/merchant/products/${product.id}` : '/merchant/products', {method: editing ? 'PATCH' : 'POST', body: JSON.stringify(payload)}); $('#modal').classList.add('hidden'); toast(editing ? '商品修改已保存' : '商品草稿已保存'); loadMerchant(); } catch (error) { toast(error.message); } finally {submit.disabled=false}
  };
}

async function changeCatalogStatus(id, status, version) {
  try { await api(`/merchant/products/${id}/status`, {method:'PATCH', body:JSON.stringify({status, expected_version:version})}); toast(status === 'ACTIVE' ? '商品已上架' : status === 'DELETED' ? '商品已移入回收站' : '商品已下架'); loadMerchant(); } catch (error) { toast(error.message); }
}

function bindCatalog() {
  $('#catalog-add')?.addEventListener('click', () => openCatalogForm());
  $('#catalog-status')?.addEventListener('change', loadCatalogProducts);
  $('#catalog-search')?.addEventListener('input', () => { clearTimeout(window.catalogSearchTimer); window.catalogSearchTimer = setTimeout(loadCatalogProducts, 250); });
}
