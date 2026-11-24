function bindAuthArt() {
  const view = $('#auth-view'), stage = $('.auth-showcase-stage', view), button = $('#auth-motion-toggle');
  const story = $('.auth-story', view);
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  const lanes = $$('[data-auth-lane]', stage).map((lane, index) => {
    const track = $('.auth-ribbon-track', lane);
    const reverse = index % 2 === 1;
    const duration = reverse ? 34000 : 28000;
    const animation = track.animate([
      {transform: reverse ? 'translate3d(-50%, 0, 0)' : 'translate3d(0, 0, 0)'},
      {transform: reverse ? 'translate3d(0, 0, 0)' : 'translate3d(-50%, 0, 0)'},
    ], {duration, iterations: Infinity, easing: 'linear'});
    animation.currentTime = reverse ? 5200 : 2400;
    return {lane, track, animation};
  });
  let manuallyPaused = false;

  const agentItems = [
    {key:'guide', title:'智能导购 Agent', desc:'多语言语义选品，自动核算目的地运费与税费。'},
    {key:'logistics', title:'跨境物流 Agent', desc:'实时追踪清关与国际干线节点，支持 7 天无忧售后。'},
    {key:'listing', title:'AI 商品上架管家', desc:'一键生成中英日三语详情，同步全网同款价格对照。'},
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
      agentTimer = setInterval(() => renderAgentFeed(agentIndex + 1), 4200);
    }
  }

  function sync() {
    const paused = manuallyPaused || reducedMotion.matches;
    const running = !paused && view.classList.contains('active-view') && !document.hidden;
    view.classList.toggle('auth-motion-paused', !running);
    lanes.forEach(({animation}) => running ? animation.play() : animation.pause());
    button.setAttribute('aria-pressed', String(paused));
    button.setAttribute('aria-label', paused ? '继续商品展示' : '暂停商品展示');
    button.title = paused ? '继续商品展示' : '暂停商品展示';
    button.disabled = reducedMotion.matches;
    button.innerHTML = `<i data-lucide="${paused?'play':'pause'}"></i>`;
    lucide.createIcons();
    syncAgentTimer(running);
    syncDestinations();
  }

  if (stage) {
    stage.addEventListener('pointerenter', () => {
      lanes.forEach(({animation}) => { animation.playbackRate = 0.32; });
    });
    stage.addEventListener('pointerleave', () => {
      lanes.forEach(({animation}) => { animation.playbackRate = 1; });
    });
  }

  agentTabs.forEach((tab, i) => {
    tab.onclick = () => {
      renderAgentFeed(i);
      const running = !(manuallyPaused || reducedMotion.matches) && view.classList.contains('active-view') && !document.hidden;
      syncAgentTimer(running);
    };
  });

  if (story) {
    story.addEventListener('pointermove', event => {
      if (manuallyPaused || reducedMotion.matches || event.pointerType === 'touch') return;
      const rect = story.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const x = ((event.clientX - rect.left) / rect.width - 0.5) * 24;
      const y = ((event.clientY - rect.top) / rect.height - 0.5) * 24;
      story.style.setProperty('--px', `${x.toFixed(1)}px`);
      story.style.setProperty('--py', `${y.toFixed(1)}px`);
    });
    story.addEventListener('pointerleave', () => {
      story.style.setProperty('--px', '0px');
      story.style.setProperty('--py', '0px');
    });
  }

  $('#region-select')?.addEventListener('change', syncDestinations);
  button.onclick = () => {manuallyPaused = !manuallyPaused;sync()};
  new MutationObserver(sync).observe(view,{attributes:true,attributeFilter:['class']});
  document.addEventListener('visibilitychange',sync);
  reducedMotion.addEventListener('change',sync);
  renderAgentFeed(0);
  sync();
}
