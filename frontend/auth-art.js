function bindAuthArt() {
  const view = $('#auth-view'), stage = $('.auth-showcase-stage', view), button = $('#auth-motion-toggle');
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  const floats = $$('.auth-product-card', stage).map((card, index) => {
    const shift=index===1?-1:1;
    return card.animate([{transform:'translate(0, 0)'},{transform:`translate(${shift*7}px, ${shift*-11}px)`}],
      {duration:[8000,9000,7000][index],direction:'alternate',iterations:Infinity,easing:'ease-in-out'});
  });
  let manuallyPaused = false;

  const agentItems = [
    {key:'guide', title:'智能导购 Agent', desc:'多语言语义选品，自动核算目的地运费与税费。'},
    {key:'logistics', title:'跨境物流 Agent', desc:'查询订单物流和退货进度。'},
    {key:'listing', title:'AI 商品上架管家', desc:'生成中英日三语草稿，审核后发布。'},
  ];
  const agentTabs = $$('[data-auth-agent]', view);
  const agentTitle = $('#auth-agent-title', view);
  const agentDesc = $('#auth-agent-desc', view);
  let agentIndex = 0;
  let agentTimer = 0;

  function renderAgentFeed(index) {
    agentIndex = (index + agentItems.length) % agentItems.length;
    const item = agentItems[agentIndex];
    agentTabs.forEach((tab, i) => {
      const selected = i === agentIndex;
      tab.classList.toggle('selected', selected);
      tab.setAttribute('aria-pressed', String(selected));
    });
    if (agentTitle && agentDesc) {
      agentTitle.textContent = item.title;
      agentDesc.textContent = item.desc;
      const screen = agentTitle.closest('.auth-agent-screen');
      if (screen) {
        screen.classList.remove('is-switching');
        void screen.offsetWidth;
        screen.classList.add('is-switching');
      }
    }
  }

  function syncDestinations() {
    const region = $('#region-select')?.value || state?.region || 'CN';
    $$('[data-auth-market]', view).forEach(pill => {
      pill.classList.toggle('is-active', pill.dataset.authMarket === region);
    });
  }

  function syncAgentTimer(running) {
    clearInterval(agentTimer);
    agentTimer = 0;
    if (running && agentTabs.length) {
      agentTimer = setInterval(() => renderAgentFeed(agentIndex + 1), 3000);
    }
  }

  function sync() {
    const paused = manuallyPaused || reducedMotion.matches;
    const running = !paused && view.classList.contains('active-view') && !document.hidden;
    view.classList.toggle('auth-motion-paused', !running);
    floats.forEach(animation => running ? animation.play() : animation.pause());
    button.setAttribute('aria-pressed', String(paused));
    button.setAttribute('aria-label', paused ? '继续商品展示' : '暂停商品展示');
    button.title = paused ? '继续商品展示' : '暂停商品展示';
    button.disabled = reducedMotion.matches;
    button.innerHTML = `<i data-lucide="${paused?'play':'pause'}"></i>`;
    lucide.createIcons();
    syncAgentTimer(running);
    syncDestinations();
  }

  agentTabs.forEach((tab, i) => {
    tab.onclick = () => {
      renderAgentFeed(i);
      const running = !(manuallyPaused || reducedMotion.matches) && view.classList.contains('active-view') && !document.hidden;
      syncAgentTimer(running);
    };
  });

  $('#region-select')?.addEventListener('change', syncDestinations);
  button.onclick = () => {manuallyPaused = !manuallyPaused;sync()};
  new MutationObserver(sync).observe(view,{attributes:true,attributeFilter:['class']});
  document.addEventListener('visibilitychange',sync);
  reducedMotion.addEventListener('change',sync);
  renderAgentFeed(0);
  sync();
}
