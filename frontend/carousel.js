let carouselTimer;
let carouselPaused = false;
let carousel;
const reducedCarouselMotion = matchMedia('(prefers-reduced-motion: reduce)');

function scheduleCarousel() {
  clearInterval(carouselTimer);
  const box = $('#product-carousel');
  if (carouselPaused || reducedCarouselMotion.matches || document.hidden || state.view !== 'store' ||
      box.matches(':hover') || box.contains(document.activeElement) || (state.showcase || []).length < 2) return;
  carouselTimer = setInterval(() => carousel?.scrollNext(reducedCarouselMotion.matches), 2000);
}

function selectCarousel(index) {
  carousel?.scrollTo(index, reducedCarouselMotion.matches);
}

function updateCarousel() {
  const items = state.showcase || [];
  if (!items.length) return;
  state.carouselIndex = carousel.selectedScrollSnap();
  $$('.carousel-slide').forEach((slide,i) => {
    const active = i === state.carouselIndex;
    slide.classList.toggle('active',active);
    slide.setAttribute('aria-hidden',String(!active));
    slide.tabIndex = active ? 0 : -1;
  });
  $$('[data-carousel-index]').forEach((button,i) => button.setAttribute('aria-pressed',String(i === state.carouselIndex)));
  const product = items[state.carouselIndex];
  $('#carousel-caption').innerHTML = `<small>${t(`精选 ${state.carouselIndex+1} / ${items.length}`)}</small><strong data-user-content>${escapeHtml(product.title)}</strong><span>${money(product.price,product.currency)}</span>`;
}

async function loadShowcase() {
  const region = state.region, version = state.identityVersion;
  if (state.showcaseRegion === region) return;
  try {
    const response = await api(`/store/products?region=${region}&lang=${state.lang}`);
    if (region !== state.region || version !== state.identityVersion) return;
    state.showcase = response.data.filter(p => p.image && p.stock > 0).slice(0,5);
    state.showcaseRegion = region;
    const box = $('#product-carousel');
    box.classList.toggle('hidden', !state.showcase.length);
    carousel?.destroy();
    $('#carousel-slides').innerHTML = state.showcase.map((p,i) =>
      `<button class="carousel-slide" data-carousel-product="${p.id}" aria-label="查看${escapeHtml(p.title)}" aria-roledescription="幻灯片"><img draggable="false" src="${escapeHtml(p.image)}" alt="${escapeHtml(p.title)}" ${i?'loading="lazy"':'fetchpriority="high"'}></button>`).join('');
    $('#carousel-dots').innerHTML = state.showcase.map((p,i) =>
      `<button data-carousel-index="${i}" aria-label="第 ${i+1} 张：${escapeHtml(p.title)}" title="${escapeHtml(p.title)}" aria-pressed="false"></button>`).join('');
    carousel = EmblaCarousel($('#carousel-viewport'), {loop:true, duration:35});
    carousel.on('select',updateCarousel).on('reInit',updateCarousel);
    carousel.on('pointerDown',()=>clearInterval(carouselTimer)).on('pointerUp',scheduleCarousel);
    $$('[data-carousel-product]').forEach(button => button.onclick = () => showProductDetail(Number(button.dataset.carouselProduct)));
    $$('[data-carousel-index]').forEach(button => button.onclick = () => {selectCarousel(Number(button.dataset.carouselIndex));scheduleCarousel()});
    updateCarousel();scheduleCarousel();
  } catch (error) { if (error.name !== 'AbortError') toast(error.message); }
}

function bindCarousel() {
  const box = $('#product-carousel');
  $('#carousel-prev').onclick = () => {carousel?.scrollPrev(reducedCarouselMotion.matches);scheduleCarousel()};
  $('#carousel-next').onclick = () => {carousel?.scrollNext(reducedCarouselMotion.matches);scheduleCarousel()};
  $('#carousel-pause').onclick = () => {
    carouselPaused = !carouselPaused;
    const button = $('#carousel-pause'), label = carouselPaused?'继续轮播':'暂停轮播';
    button.title=label;button.setAttribute('aria-label',label);
    button.innerHTML=`<i data-lucide="${carouselPaused?'play':'pause'}"></i>`;
    lucide.createIcons();scheduleCarousel();
  };
  box.onkeydown = event => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    if(event.key==='ArrowLeft')carousel?.scrollPrev(reducedCarouselMotion.matches);else carousel?.scrollNext(reducedCarouselMotion.matches);
    scheduleCarousel();
  };
  ['mouseenter','mouseleave','focusin'].forEach(name=>box.addEventListener(name,scheduleCarousel));
  box.addEventListener('focusout',()=>requestAnimationFrame(scheduleCarousel));
  document.addEventListener('visibilitychange',scheduleCarousel);
  reducedCarouselMotion.addEventListener('change',scheduleCarousel);
}
