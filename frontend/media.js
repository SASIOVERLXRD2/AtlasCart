function imagePickerMarkup() {
  return `<div class="image-picker"><div class="image-dropzone" tabindex="0" role="button" aria-label="选择图片或拖入此处">
    <i data-lucide="image-plus"></i><b>选择图片或拖入此处</b><span>PNG、JPEG、GIF、WebP；单张不超过 2MB，合计最多 8 张。</span>
    <input name="image_files" type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple aria-label="选择文件">
    </div><p class="image-error hidden" role="alert"></p><div class="image-previews"></div></div>`;
}
function bindImagePicker(form) {
  const picker=$('.image-picker',form),zone=$('.image-dropzone',picker),input=$('[name="image_files"]',picker);
  let files=[];
  function update(added=[]) {
    const error=$('.image-error',picker);
    const invalid=added.find(file=>!['image/png','image/jpeg','image/gif','image/webp'].includes(file.type)||file.size>2_000_000);
    const next=[...files];
    for(const file of added)if(!next.some(item=>item.name===file.name&&item.size===file.size&&item.lastModified===file.lastModified))next.push(file);
    const urls=(form.elements.image_urls?.value||'').split('\n').filter(line=>line.trim());
    const message=invalid?'仅支持 PNG、JPEG、GIF、WebP，单张图片不超过 2MB。':next.length+urls.length>8?'图片地址与上传文件合计最多 8 张。':'';
    error.textContent=t(message);error.classList.toggle('hidden',!message);
    if(message)return;
    files=next;
    const transfer=new DataTransfer();files.forEach(file=>transfer.items.add(file));input.files=transfer.files;
    const previews=$('.image-previews',picker);
    previews.querySelectorAll('img').forEach(img=>URL.revokeObjectURL(img.src));
    previews.innerHTML=files.map((file,index)=>`<div class="image-preview"><img alt="${escapeHtml(file.name)}"><button type="button" data-remove-image="${index}" aria-label="${t('移除')} ${escapeHtml(file.name)}">×</button><small data-user-content>${escapeHtml(file.name)}</small></div>`).join('');
    $$('img',previews).forEach((img,index)=>{img.src=URL.createObjectURL(files[index]);img.onload=()=>URL.revokeObjectURL(img.src)});
    $$('[data-remove-image]',previews).forEach(button=>button.onclick=()=>{files.splice(Number(button.dataset.removeImage),1);update()});
  }
  input.onchange=()=>{const added=[...input.files];const transfer=new DataTransfer();files.forEach(file=>transfer.items.add(file));input.files=transfer.files;update(added)};
  zone.onclick=event=>{if(event.target!==input)input.click()};
  zone.onkeydown=event=>{if(event.target===zone&&['Enter',' '].includes(event.key)){event.preventDefault();input.click()}};
  zone.ondragover=event=>{event.preventDefault();zone.classList.add('dragging')};
  zone.ondragleave=event=>{if(!zone.contains(event.relatedTarget))zone.classList.remove('dragging')};
  zone.ondrop=event=>{event.preventDefault();zone.classList.remove('dragging');update([...event.dataTransfer.files])};
  lucide.createIcons();
}
