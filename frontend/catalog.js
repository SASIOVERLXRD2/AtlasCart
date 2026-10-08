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
    <td>${catalogStatus(p.status)}</td><td>${money(p.price_cny, 'CNY')}</td>
    <td><strong class="${p.low_stock ? 'stock-warn' : ''}">${p.stock}</strong></td>
    <td class="catalog-actions">
      ${p.status === 'DELETED' ? `<button data-catalog-restore="${p.id}" data-version="${p.version}">恢复草稿</button>` : `<button data-catalog-edit="${p.id}">编辑</button><button data-catalog-status="${p.id}" data-status="${p.status === 'ACTIVE' ? 'DRAFT' : 'ACTIVE'}" data-version="${p.version}">${p.status === 'ACTIVE' ? '下架' : '上架'}</button><button class="danger" data-catalog-delete="${p.id}" data-version="${p.version}">删除</button>`}
    </td></tr>`).join('') : '<tr><td colspan="5" class="catalog-empty">没有符合条件的商品</td></tr>';
  $$('[data-catalog-edit]', body).forEach(button => button.onclick = () => openCatalogForm(items.find(p => p.id === Number(button.dataset.catalogEdit))));
  $$('[data-catalog-status]', body).forEach(button => button.onclick = () => changeCatalogStatus(Number(button.dataset.catalogStatus), button.dataset.status, Number(button.dataset.version)));
  $$('[data-catalog-delete]', body).forEach(button => button.onclick = () => changeCatalogStatus(Number(button.dataset.catalogDelete), 'DELETED', Number(button.dataset.version)));
  $$('[data-catalog-restore]', body).forEach(button => button.onclick = () => changeCatalogStatus(Number(button.dataset.catalogRestore), 'DRAFT', Number(button.dataset.version)));
}

async function loadCatalogProducts() {
  const status = $('#catalog-status')?.value || '';
  const q = encodeURIComponent($('#catalog-search')?.value.trim() || '');
  try {
    const result = await api(`/merchant/products?status=${status}&q=${q}`);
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
    <div class="two-fields"><label>分类<select name="category"><option>旅行装备</option><option>数码配件</option><option>户外生活</option></select></label><label>价格（分）<input type="number" name="price_cny" min="1" required value="${editing ? product.price_cny : 29900}"></label></div>
    <div class="two-fields"><label>库存<input type="number" name="stock" min="0" max="100000" required value="${editing ? product.stock : 20}"></label><label>标签（逗号分隔）<input name="tags" value="${editing ? escapeHtml(product.tags.join(',')) : ''}"></label></div>
    <div class="two-fields"><label>英文标题<input name="en" maxlength="120" value="${editing ? escapeHtml(product.translations.en || '') : ''}"></label><label>日文标题<input name="ja" maxlength="120" value="${editing ? escapeHtml(product.translations.ja || '') : ''}"></label></div>
    <div class="form-actions"><button type="button" class="outline-btn" id="catalog-cancel">取消</button><button class="primary-btn">${editing ? '保存修改' : '保存草稿'}</button></div></form>`;
  const category = $('#catalog-form [name="category"]'); if (editing) category.value = product.category;
  $('#catalog-cancel').onclick = () => $('#modal').classList.add('hidden');
  $('#catalog-form').onsubmit = async event => {
    event.preventDefault(); const data = Object.fromEntries(new FormData(event.target));
    const translations = {}; if (data.en.trim()) translations.en = data.en.trim(); if (data.ja.trim()) translations.ja = data.ja.trim();
    const payload = {title:data.title, description:data.description, category:data.category, price_cny:Number(data.price_cny), stock:Number(data.stock), tags:data.tags.split(',').map(x => x.trim()).filter(Boolean), translations};
    if (editing) payload.expected_version = product.version;
    try { await api(editing ? `/merchant/products/${product.id}` : '/merchant/products', {method: editing ? 'PATCH' : 'POST', body: JSON.stringify(payload)}); $('#modal').classList.add('hidden'); toast(editing ? '商品修改已保存' : '商品草稿已保存'); loadCatalogProducts(); } catch (error) { toast(error.message); }
  };
}

async function changeCatalogStatus(id, status, version) {
  try { await api(`/merchant/products/${id}/status`, {method:'PATCH', body:JSON.stringify({status, expected_version:version})}); toast(status === 'ACTIVE' ? '商品已上架' : status === 'DELETED' ? '商品已移入回收站' : '商品已下架'); loadCatalogProducts(); } catch (error) { toast(error.message); }
}

function bindCatalog() {
  $('#catalog-add')?.addEventListener('click', () => openCatalogForm());
  $('#catalog-status')?.addEventListener('change', loadCatalogProducts);
  $('#catalog-search')?.addEventListener('input', () => { clearTimeout(window.catalogSearchTimer); window.catalogSearchTimer = setTimeout(loadCatalogProducts, 250); });
}
