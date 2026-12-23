// Runs against disposable services and a temporary database. No demo data is touched.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {existsSync, mkdirSync} = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');
const root = path.resolve(__dirname, '..');
const venvPython = path.join(root, '.venv', process.platform === 'win32' ? 'Scripts' : 'bin', process.platform === 'win32' ? 'python.exe' : 'python');
const python = process.env.PYTHON || (existsSync(venvPython) ? venvPython : (process.platform === 'win32' ? 'python' : 'python3'));
const pythonServer = `
import json, threading, tempfile, socket, base64, struct, zlib, hashlib, os
os.environ['LANGFUSE_TRACING_ENABLED'] = 'false'
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer, SimpleHTTPRequestHandler
import uvicorn
import httpx
import backend.app as api
from backend import integrations
def offline_text(messages):
 question = messages[-1]['content'].splitlines()[0]
 assert question not in {'用户：预算300美元可以买什么', '用户：What can I buy for $300', '用户：这款多少钱',
                         '用户：Who are you', '用户：给耳机写一首诗'}
 if '浏览器无效编号夹具' in question:
  candidates = json.loads(messages[-1]['content'].splitlines()[-1].split('：', 1)[1])
  assert {p['id'] for p in candidates} == {54}
  return '{"intent":"shopping","status":"matched","product_ids":[54,13]}'
 limits = {'用户：我的预算就三百块可以买什么': 30000, '用户：我只有三百块钱,能买啥': 30000,
           '用户：预算256.03元可以买什么': 25603}
 if question in limits:
  limit = limits[question]
  assert len(messages) == 2 and f'{limit} CNY' in messages[0]['content']
  candidates = json.loads(messages[-1]['content'].splitlines()[-1].split('：', 1)[1])
  assert candidates and all(p['currency'] == 'CNY' and p['price'] <= limit for p in candidates)
  if limit == 25603:
   assert {p['price'] for p in candidates if p['id'] in {49,50,51}} == {25602,25603}
   return '{"intent":"shopping","status":"matched","product_ids":[50,49]}'
  return '{"intent":"shopping","status":"matched","product_ids":[54,1]}'
 if '商品资料草稿' in messages[0]['content']:
  return json.dumps({'description':'用于浏览器验证的跨境商品，具体使用条件请向商家确认。',
   'en':'Browser test item','ja':'ブラウザテスト商品','tags':['测试'],
   'description_translations':{'en':'A cross-border test item. Confirm usage requirements with the merchant.',
    'ja':'テスト用の越境商品です。使用条件は販売者にご確認ください。'}},ensure_ascii=False)
 return '{"intent":"shopping","status":"need_clarification","product_ids":[]}'
class TextProvider(BaseHTTPRequestHandler):
 def log_message(self, *args): pass
 def do_POST(self):
  body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  messages=body['messages']
  if '商品资料草稿' not in messages[0]['content']:
   assert len(messages)==2 and body['temperature']==0 and body['enable_thinking'] is False
   assert body['response_format']=={'type':'json_object'}
  raw=json.dumps({'model':'browser-test-model',
   'usage':{'prompt_tokens':300,'completion_tokens':132,'total_tokens':432},
   'choices':[{'message':{'content':offline_text(messages)}}]}).encode()
  self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers()
  self.wfile.write(raw)
text_provider=ThreadingHTTPServer(('127.0.0.1',0),TextProvider)
threading.Thread(target=text_provider.serve_forever,daemon=True).start()
integrations.QWEN_BASE_URL = f'http://127.0.0.1:{text_provider.server_port}'
integrations.QWEN_API_KEY = 'browser-test-key'
async def bundle_model(self, url, *, json, **kwargs):
 import json as serializer
 policy = serializer.loads(json['messages'][1]['content'])
 tool_rounds = [message for message in json['messages'] if message['role']=='tool']
 if not tool_rounds:
  name, arguments = 'search_products', {'queries':['背包','耳机','出差配件']}
 else:
  required = policy['required'].get('背包', 1)
  if policy['budget_minor']==100000 and policy['required']=={'背包':2,'耳机':1}:
   groups=serializer.loads(tool_rounds[0]['content'])['results']
   assert 1 not in {p['id'] for group in groups for p in group['products']}
   if len(tool_rounds)>1:
    assert serializer.loads(tool_rounds[-1]['content'])['errors']==['search_for_product_first']
   accessory=5
  else:
   accessory = 5 if required==1 and len(tool_rounds)==1 else 3
  name, arguments = 'quote_bundle', {'items':[{'product_id':1,'quantity':required},{'product_id':accessory,'quantity':1}]}
 return httpx.Response(200, request=httpx.Request('POST',url), json={
  'model':'browser-test-model','choices':[{'message':{'role':'assistant','content':None,'tool_calls':[
   {'id':f'call-{len(tool_rounds)}','type':'function','function':{'name':name,'arguments':serializer.dumps(arguments)}}]}}],
  'usage':{'prompt_tokens':10,'completion_tokens':5,'total_tokens':15}})
httpx.AsyncClient.post = bundle_model
api.amap_geocode = lambda address: {'上海市浦东新区世纪大道1号': (121.4998,31.2397), '江西省赣州市南康区东山镇': (114.94,25.83)}.get(address)
api.amap_config = lambda: {'js_key': '', 'security_code': ''}
# A deterministic answer exists only in this disposable test process.
api.secrets.choice = lambda seq: 'A' if isinstance(seq,str) else seq[0]
with tempfile.TemporaryDirectory() as directory:
 api.DB_PATH = Path(directory) / 'browser.db'
 api.init_db()
 # Three distinct local PNG fixtures test decoding and gallery navigation offline.
 def png(color):
  def chunk(kind, data):
   return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data))
  raw=b'\\x89PNG\\r\\n\\x1a\\n'+chunk(b'IHDR',struct.pack('!2I5B',16,16,8,2,0,0,0))
  raw+=chunk(b'IDAT',zlib.compress((b'\\x00'+bytes(color)*16)*16))+chunk(b'IEND',b'')
  return 'data:image/png;base64,'+base64.b64encode(raw).decode()
 conn=api.db()
 conn.execute("INSERT INTO users(id,email,password_hash,display_name,role,created_at) VALUES(?,?,?,?,?,?)",
  ('USR-EMPTY-MERCHANT','empty-merchant@example.com',api.hash_password('empty1234'),'空目录商家','merchant',api.now()))
 conn.execute("UPDATE products SET title='耐热玻璃杯（旅行便携咖啡滤杯）' WHERE id=6")
 conn.executemany('UPDATE products SET price_cny=? WHERE id=?', [(25602,49),(25603,50),(25604,51)])
 # Synthetic Taobao snapshots exist only in the disposable test database.
 for i in range(2):
  offer=api.TaobaoOffer(title=f'淘宝背包测试样品{i+1}',shop_name='浏览器测试店铺',
   sku='15L 防水旅行背包',similarity_note='同类背包、容量与材质相似',
   price_cny=26900+i*1000,sales_text=f'月销{10000-i*1000}+',
   source_url=f'https://item.taobao.com/item.htm?id={100001+i}',captured_at=api.now())
  conn.execute('INSERT INTO taobao_comparisons VALUES(?,?,?,?,?)',
   (1,offer.source_url,offer.model_dump_json(),'USR-MERCHANT',api.now()))
 conn.commit();conn.close()
 class Handler(SimpleHTTPRequestHandler):
  def __init__(self, *args, **kwargs):
   super().__init__(*args, directory=str(api.ROOT / 'frontend'), **kwargs)
  def log_message(self, *args): pass
  def end_headers(self):
   self.send_header('Cache-Control', 'no-store');super().end_headers()
 frontend = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
 threading.Thread(target=frontend.serve_forever, daemon=True).start()
 sock = socket.socket();sock.bind(('127.0.0.1',0))
 api_port = sock.getsockname()[1]
 media = api.DB_PATH.parent / 'media';media.mkdir()
 images = []
 for i,color in enumerate(((36,112,112),(225,156,102),(169,185,202))):
  raw = base64.b64decode(png(color).split(',',1)[1])
  name = hashlib.sha256(raw).hexdigest()+'.png'
  (media / name).write_bytes(raw)
  if i == 0: (media / (name+'.ai.json')).write_text('{"origin":"ai_generated"}', encoding='utf-8')
  images.append(f'http://127.0.0.1:{api_port}/api/v1/media/{name}')
 conn=api.db()
 photos={1:'backpack.webp',5:'headphones.webp'}
 for product_id in range(1,6):
  gallery=images
  if product_id in photos:
   raw=(api.ROOT / 'frontend' / 'assets' / 'auth' / photos[product_id]).read_bytes()
   name=hashlib.sha256(raw).hexdigest()+'.webp'
   (media / name).write_bytes(raw)
   (media / (name+'.ai.json')).write_text('{"origin":"ai_generated"}', encoding='utf-8')
   gallery=[f'http://127.0.0.1:{api_port}/api/v1/media/{name}',*images[1:]]
  conn.execute('UPDATE products SET images=? WHERE id=?',(json.dumps(gallery),product_id))
 conn.commit();conn.close()
 api.app.add_middleware(api.CORSMiddleware, allow_origins=[f'http://127.0.0.1:{frontend.server_port}'], allow_methods=['*'], allow_headers=['*'])
 server = uvicorn.Server(uvicorn.Config(api.app, log_level='error'))
 print(json.dumps({'frontend': frontend.server_port, 'api': api_port}),flush=True)
 server.run(sockets=[sock])
`;
const timeout = ms => new Promise(resolve => setTimeout(resolve, ms));
function contrastRatio(first, second) {
  const luminance = color => color.match(/[\d.]+/g).slice(0,3).map(value=>{
    const c=Number(value)/255;
    return c<=0.04045?c/12.92:((c+0.055)/1.055)**2.4;
  }).reduce((sum,c,i)=>sum+c*[0.2126,0.7152,0.0722][i],0);
  const [light,dark]=[luminance(first),luminance(second)].sort((a,b)=>b-a);
  return (light+0.05)/(dark+0.05);
}
(async()=>{
  const child=spawn(python,['-u','-c',pythonServer],{cwd:root,stdio:['ignore','pipe','pipe']});
  let browser;
  try{
    const ports=await new Promise((resolve,reject)=>{
      let output='',errors='';const timer=setTimeout(()=>reject(new Error('Browser test services timed out: '+errors)),15000);
      child.stderr.on('data',chunk=>errors+=chunk);
      child.stdout.on('data',chunk=>{output+=chunk;const line=output.split('\n')[0];try{const value=JSON.parse(line);clearTimeout(timer);resolve(value)}catch{}});
      child.on('exit',code=>{clearTimeout(timer);reject(new Error(`Test service exited ${code}: ${errors}`))});
    });
    const api=`http://127.0.0.1:${ports.api}/api/v1`, url=`http://127.0.0.1:${ports.frontend}`;
    for(let attempt=0;attempt<100;attempt++){try{if((await fetch(api+'/health')).ok)break}catch{}await timeout(30)}
    browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||chromium.executablePath()});
    const context=await browser.newContext();const page=await context.newPage();page.setDefaultTimeout(12000);const errors=[];
    await context.route(/^https?:\/\/(?!127\.0\.0\.1:)/,route=>route.abort());
    page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/app.js',async route=>{const response=await route.fetch();await route.fulfill({response,body:(await response.text()).replace('http://127.0.0.1:8188/api/v1',api)})});
    await page.goto(url);
    await page.waitForFunction(()=>state.products.length===54);
    const visible=async selector=>page.locator(selector).isVisible();
    const bodyState=name=>page.locator('body').getAttribute(`data-${name}`);
    async function chooseMarket(region){
      const select=page.locator('#region-select');
      if(await select.isVisible())await select.selectOption(region);
      else await page.locator(`[data-market-option="${region}"]`).press('Enter');
      await page.waitForFunction(region=>state.region===region&&!document.querySelector('#region-select').disabled,region);
    }
    async function noPageOverflow(label){
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${label}: viewport overflows`);
    }
    async function headerFits(){
      assert.equal(await page.locator('.topbar').evaluate(header=>{
        const boxes=[...header.children].filter(el=>el.getClientRects().length).map(el=>el.getBoundingClientRect());
        return boxes.every((a,i)=>a.left>=0&&a.right<=innerWidth&&boxes.slice(i+1).every(b=>
          a.right<=b.left||b.right<=a.left||a.bottom<=b.top||b.bottom<=a.top));
      }),true,'Top bar groups must fit without overlap');
    }
    async function screenshot(name){
      if(!process.env.ATLAS_BROWSER_SCREENSHOT_DIR)return;
      mkdirSync(process.env.ATLAS_BROWSER_SCREENSHOT_DIR,{recursive:true});
      await page.waitForFunction(()=>[...document.getAnimations()].every(animation=>
        animation.animationName!=='auth-enter'||animation.playState==='finished'));
      // Capture native loops as rendered; cancelling/restoring them changes the lifecycle under test.
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      await page.screenshot({path:path.join(process.env.ATLAS_BROWSER_SCREENSHOT_DIR,name+'.png'),animations:'allow'});
    }
    async function checkAuthSlider(mode,reduced=false){
      const selector=`#auth-${mode}-tab`;
      assert.equal(await page.locator(selector).getAttribute('aria-pressed'),'true');
      assert.equal(await page.locator('.auth-tabs button[aria-pressed="true"]').count(),1);
      await page.waitForFunction(selector=>{
        const tabs=document.querySelector('.auth-tabs'),slider=getComputedStyle(tabs,'::before');
        const offset=slider.transform==='none'?0:new DOMMatrix(slider.transform).m41;
        const start=tabs.getBoundingClientRect().left+tabs.clientLeft+parseFloat(slider.left)+offset;
        const button=document.querySelector(selector).getBoundingClientRect();
        return Math.abs(start-button.left)<2&&Math.abs(start+parseFloat(slider.width)-button.right)<2;
      },selector);
      const [fill,border,track,animation]=await page.locator('.auth-tabs').evaluate(tabs=>{
        const slider=getComputedStyle(tabs,'::before');
        return [slider.backgroundColor,slider.borderLeftColor,getComputedStyle(tabs).backgroundColor,slider.animationName];
      });
      assert.notEqual(fill,track,'The active slider must have its own fill');
      assert.ok(contrastRatio(border,track)>=3,'The slider outline must be legible against the track');
      assert.equal(animation,reduced?'none':`auth-tab-${mode}`);
    }
    async function authBrandFits(){
      await noPageOverflow('Auth brand');
      const bounds=await page.locator('.auth-story h1').evaluate(heading=>{
        const range=document.createRange();range.selectNodeContents(heading);
        const text=range.getBoundingClientRect(),box=heading.getBoundingClientRect();
        const art=heading.closest('.auth-story').querySelector('.auth-showcase-stage').getBoundingClientRect();
        return {brand:heading.textContent,text:[text.left,text.right,text.bottom],box:[box.left,box.right],art:[art.left,art.top]};
      });
      const {brand,text:[left,right,bottom],box,art}=bounds;
      assert.equal(brand,'AtlasCart');
      assert.ok(right>left&&left>=box[0]&&right<=box[1]&&(right<=art[0]||bottom<=art[1]),
        `AtlasCart must fit without overlapping the product strip: ${JSON.stringify(bounds)}`);
    }
    const nebula=page.locator('#nebula-backdrop');
    assert.equal(await bodyState('market'),'CN');
    assert.equal(await bodyState('view'),'store');
    assert.equal(await bodyState('agent-state'),'closed');
    assert.deepEqual(await nebula.evaluate(el=>{
      const css=getComputedStyle(el);
      return [css.position,css.pointerEvents,el.children.length,+css.zIndex<+getComputedStyle(document.querySelector('#app')).zIndex];
    }),['fixed','none',4,true]);
    await page.waitForFunction(()=>document.querySelectorAll('#nebula-backdrop span').length===4&&
      [...document.querySelectorAll('#nebula-backdrop span')].every(el=>el.getAnimations().some(item=>item.animationName==='nebula-drift'&&item.playState==='running')));
    const light=()=>nebula.locator('span').evaluateAll(elements=>elements.map(el=>Number(getComputedStyle(el).opacity)));
    const cn=await light();assert.ok(cn[0]>cn[2]);
    // Dispatch the visibility lifecycle deterministically; headless Chrome can keep multiple tabs visible.
    await page.evaluate(()=>{
      Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));
    });
    assert.equal(await bodyState('motion'),'paused');
    assert.equal(await nebula.locator('span').first().evaluate(el=>getComputedStyle(el).animationPlayState),'paused');
    await page.evaluate(()=>{delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))});
    assert.equal(await bodyState('motion'),'running');
    await page.emulateMedia({reducedMotion:'reduce'});
    assert.equal(await nebula.locator('span').first().evaluate(el=>getComputedStyle(el).animationName),'none');
    await page.focus('#open-guide');await page.keyboard.press('Enter');
    assert.equal(await bodyState('agent-state'),'open');
    assert.deepEqual(await page.locator('#guide-drawer').evaluate(el=>[el.inert,getComputedStyle(el).transitionDuration]),[false,'0s']);
    await page.keyboard.press('Escape');
    assert.equal(await bodyState('agent-state'),'closed');
    assert.equal(await page.locator('#open-guide').evaluate(el=>document.activeElement===el),true);
    assert.ok(await page.locator('#guide-drawer').evaluate(el=>el.getBoundingClientRect().left>=innerWidth-1));
    await page.emulateMedia({reducedMotion:'no-preference'});
    await page.click('[data-carousel-index="0"]');
    await page.waitForFunction(()=>document.querySelector('.carousel-slide.active img')?.naturalWidth>=400);
    await headerFits();
    assert.equal(await page.locator('#store-view .product-area .toolbar').count(),1);
    assert.equal(await page.locator('[data-market-option="CN"]').getAttribute('aria-pressed'),'true');
    const marketControl=page.locator('.market-select');
    assert.doesNotMatch(await marketControl.ariaSnapshot(),/combobox/);
    await page.locator('.main-nav .nav-btn.active').focus();
    const marketTabOrder=async steps=>{
      const order=[];
      for(let index=0;index<steps;index++){
        await page.keyboard.press('Tab');
        order.push(await page.evaluate(()=>document.activeElement.dataset.marketOption||document.activeElement.id));
      }
      return order;
    };
    assert.deepEqual(await marketTabOrder(4),['CN','US','JP','login-button']);
    await screenshot('nebula-store-cn-desktop');
    await page.setViewportSize({width:390,height:844});
    await noPageOverflow('CN storefront at 390px');
    await headerFits();
    assert.match(await marketControl.ariaSnapshot(),/combobox "目的地"/);
    assert.doesNotMatch(await marketControl.ariaSnapshot(),/button/);
    await page.locator('.main-nav .nav-btn.active').focus();
    assert.deepEqual(await marketTabOrder(2),['region-select','login-button']);
    await screenshot('nebula-store-cn-mobile');
    await page.setViewportSize({width:1280,height:720});
    const focusIs=selector=>page.locator(selector).evaluate(el=>el===document.activeElement);
    const catalogFor=region=>page.waitForFunction(region=>!document.querySelector('#region-select').disabled&&
      state.products.length===54&&state.products.every(p=>p.currency==={CN:'CNY',US:'USD',JP:'JPY'}[region]),region);
    await page.locator('.main-nav .nav-btn.active').focus();
    assert.deepEqual(await marketTabOrder(2),['CN','US']);
    await page.keyboard.press('Enter');await catalogFor('US');
    assert.equal(await focusIs('[data-market-option="US"]'),true,'Desktop market refresh must restore the US button focus');
    await screenshot('testfix-market-desktop-us');
    assert.deepEqual(await marketTabOrder(1),['JP']);

    await page.setViewportSize({width:390,height:844});
    const regionSelect=page.locator('#region-select');
    await page.locator('.main-nav .nav-btn.active').focus();
    assert.deepEqual(await marketTabOrder(1),['region-select']);
    await regionSelect.selectOption('JP');await catalogFor('JP');
    assert.equal(await focusIs('#region-select'),true,'Mobile market refresh must restore native select focus');
    await screenshot('testfix-market-mobile-jp');
    assert.deepEqual(await marketTabOrder(1),['login-button']);

    const marketCatalog=target=>target.origin===new URL(api).origin&&
      target.pathname==='/api/v1/store/products'&&target.searchParams.has('sort');
    const failMarket=route=>route.fulfill({status:503,json:{detail:'Offline market refresh fixture'}});
    await page.route(marketCatalog,failMarket);
    await regionSelect.focus();await chooseMarket('US');
    assert.equal(await page.locator('#toast').innerText(),'Offline market refresh fixture');
    assert.equal(await focusIs('#region-select'),true,'Failed refresh must also restore focus');
    await page.unroute(marketCatalog,failMarket);

    let releaseMarket,enteredMarket;
    const marketPending=new Promise(resolve=>enteredMarket=resolve),marketGate=new Promise(resolve=>releaseMarket=resolve);
    const holdMarket=async route=>{
      const response=await route.fetch();
      enteredMarket();
      await marketGate;
      await route.fulfill({response});
    };
    await page.route(marketCatalog,holdMarket);
    await regionSelect.selectOption('CN');await marketPending;
    try{
      assert.equal(await regionSelect.isDisabled(),true);
      await page.locator('#search-input').focus();
    }finally{releaseMarket()}
    await catalogFor('CN');
    assert.equal(await focusIs('#search-input'),true,'Market refresh must not steal focus that the user moved');
    await page.unroute(marketCatalog,holdMarket);
    await page.setViewportSize({width:1280,height:720});
    await page.fill('#search-input','旅行背包');await page.keyboard.press('Enter');
    await page.waitForFunction(()=>state.query==='旅行背包'&&state.products.some(product=>product.id===1)&&state.products.length<54);
    await page.click('[data-layout="list"]');
    await page.waitForFunction(()=>document.querySelector('#product-grid.list-layout [data-detail="1"] img')?.naturalWidth===420);
    await screenshot('nebula-store-list-desktop');
    await page.click('[data-layout="grid"]');await page.click('#clear-filter');
    await page.waitForFunction(()=>state.products.length===54);
    assert.equal(await visible('#login-button'),true);assert.equal(await visible('#register-button'),true);assert.equal(await visible('#user-avatar'),false);
    assert.equal(await visible('[data-view="merchant"]'),false);
    assert.equal(await visible('[data-view="orders"]'),false);
    assert.equal(await page.locator('input[name="category"]').count(),25);
    assert.equal(await page.locator('.topbar #region-select').count(),1);
    await page.click('[data-market-option="US"]');
    await page.waitForFunction(()=>state.products.length===54&&state.products.every(p=>p.currency==='USD')&&!document.querySelector('#region-select').disabled);
    assert.equal(await bodyState('market'),'US');
    await page.waitForFunction(()=>{
      const layers=document.querySelector('#nebula-backdrop').children;
      return Number(getComputedStyle(layers[2]).opacity)>.84&&Number(getComputedStyle(layers[0]).opacity)<.18;
    });
    assert.equal(await page.locator('html').getAttribute('lang'),'en');
    assert.equal(await page.locator('[data-view="orders"]').innerText(),'My orders');
    assert.equal(await page.locator('#search-input').getAttribute('placeholder'),'Try: a lightweight backpack for a short trip to Japan');
    assert.equal(await page.locator('#product-grid .product-info p').first().innerText(),await page.evaluate(()=>state.products[0].description_translations.en));
    await screenshot('store-english-desktop');
    await page.selectOption('#sort-select','personalized');
    const reason=page.locator('#product-grid .product-info > small').first();
    assert.match(await reason.innerText(),/Highly rated and available for your destination/);
    const [reasonColor,accentColor,surface]=await reason.evaluate(node=>[
      getComputedStyle(node).color,getComputedStyle(document.querySelector('#store-view .section-kicker')).color,
      getComputedStyle(document.querySelector('#store-view .view-toggle')).backgroundColor
    ]);
    assert.equal(reasonColor,accentColor);
    assert.ok(contrastRatio(reasonColor,surface)>=4.5,'Recommendation text must contrast with the dark surface');
    await reason.scrollIntoViewIfNeeded();await screenshot('review-recommendation-reason');
    await page.selectOption('#sort-select','featured');
    await page.waitForFunction(()=>state.products.length===54);await page.evaluate(()=>scrollTo(0,0));
    await page.evaluate(()=>showProductDetail(1));await page.waitForSelector('.product-description');
    await chooseMarket('JP');
    assert.equal(await bodyState('market'),'JP');
    await page.waitForFunction(()=>Number(getComputedStyle(document.querySelector('#nebula-backdrop span:last-child')).opacity)>.86);
    assert.equal(await page.locator('.product-description').innerText(),(await page.evaluate(()=>api('/store/products/1?region=JP&lang=ja'))).data.description);
    await page.click('#detail-close');await chooseMarket('US');
    await page.waitForFunction(()=>!document.querySelector('#region-select').disabled);
    assert.equal(await visible('#modal'),false,'A closed dialog must stay closed when changing market');
    await page.click('#login-button');
    await checkAuthSlider('login');await authBrandFits();await screenshot('review-auth-login-slider');
    await page.locator('#auth-register-tab').press('Enter');
    await checkAuthSlider('register');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'auth-register-tab');
    await screenshot('review-auth-register-slider');
    await page.fill('#auth-form [name="email"]','keep-on-language-change@example.com');
    assert.equal(await bodyState('view'),'auth');
    await page.waitForFunction(()=>document.querySelectorAll('.auth-product-thumb img').length===3&&[...document.querySelectorAll('.auth-product-thumb img')].every(image=>image.complete&&image.naturalWidth>0));
    await page.waitForFunction(()=>[...document.querySelectorAll('.auth-product-card')].every(element=>element.getAnimations()[0]?.playState==='running'));
    const artTransforms=()=>page.locator('.auth-product-card').evaluateAll(elements=>elements.map(element=>getComputedStyle(element).transform));
    const initialPositions=await artTransforms();await timeout(300);
    assert.notDeepEqual(await artTransforms(),initialPositions,'The three product panels must float while auth is active');
    await page.click('#auth-motion-toggle');assert.equal(await page.locator('#auth-motion-toggle').getAttribute('aria-pressed'),'true');
    assert.equal(await nebula.locator('span').first().evaluate(el=>getComputedStyle(el).animationPlayState),'paused');
    await page.waitForFunction(()=>[...document.querySelectorAll('.auth-product-card')].every(element=>element.getAnimations().every(animation=>animation.playState==='paused'&&!animation.pending)));
    const pausedPositions=await artTransforms();await timeout(150);assert.deepEqual(await artTransforms(),pausedPositions);
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.waitForFunction(()=>document.querySelector('#auth-motion-toggle').disabled);
    await checkAuthSlider('register',true);
    assert.equal(await page.locator('.auth-product-card').evaluateAll(elements=>elements.every(element=>element.getAnimations()[0].playState==='paused')),true);
    await page.emulateMedia({reducedMotion:'no-preference'});
    await page.waitForFunction(()=>!document.querySelector('#auth-motion-toggle').disabled);
    await page.click('#auth-motion-toggle');
    assert.equal(await page.locator('#auth-register-tab').getAttribute('aria-pressed'),'true');
    await page.fill('#auth-form [name="password"]','visible-test-password');
    await page.click('#toggle-password');assert.equal(await page.locator('[name="password"]').getAttribute('type'),'text');
    assert.equal(await page.inputValue('[name="password"]'),'visible-test-password');
    await page.click('#toggle-password');assert.equal(await page.locator('[name="password"]').getAttribute('type'),'password');
    await screenshot('auth-register-desktop');
    await chooseMarket('JP');
    await page.waitForFunction(()=>state.lang==='ja'&&!document.querySelector('#region-select').disabled);
    assert.equal(await page.locator('#auth-content h2').innerText(),'アカウントを作成');
    assert.equal(await page.inputValue('#auth-form [name="email"]'),'keep-on-language-change@example.com');
    await page.setViewportSize({width:390,height:844});await authBrandFits();await screenshot('auth-japanese-mobile');
    await page.setViewportSize({width:320,height:760});await authBrandFits();await screenshot('auth-japanese-320');
    assert.equal(await page.locator('.auth-showcase-stage').evaluate(stage=>{const box=stage.getBoundingClientRect(),story=stage.closest('.auth-story').getBoundingClientRect();return box.left>=story.left-1&&box.right<=story.right+1&&box.bottom<=story.bottom+1}),true);
    assert.equal(await page.locator('.auth-product-card').evaluateAll(elements=>elements.every(element=>element.getAnimations().length===1)),true,'Resizing must retain one animation per product');
    assert.equal(await page.locator('#auth-form input:not([type="hidden"])').evaluateAll(inputs=>inputs.every(input=>{const box=input.getBoundingClientRect();return box.left>=0&&box.right<=innerWidth})),true);
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.locator('#auth-login-tab').press('Space');
    await checkAuthSlider('login',true);
    assert.equal(await page.evaluate(()=>document.activeElement.id),'auth-login-tab');
    await authBrandFits();await screenshot('review-auth-japanese-login-320');
    await page.emulateMedia({reducedMotion:'no-preference'});
    await chooseMarket('CN');
    await page.waitForFunction(()=>state.lang==='zh'&&!document.querySelector('#region-select').disabled);
    await page.click('#auth-cancel');await page.setViewportSize({width:1280,height:720});
    await page.waitForFunction(()=>[...document.querySelectorAll('.auth-product-card')].every(element=>element.getAnimations()[0].playState==='paused'));
    await page.waitForSelector('.carousel-slide.active img');
    assert.equal(await page.locator('.carousel-slide').count(),5);
    assert.equal(new Set(await page.locator('[data-carousel-product]').evaluateAll(items=>items.map(item=>item.dataset.carouselProduct))).size,5);
    await page.waitForFunction(()=>[...document.querySelectorAll('.carousel-slide img')].every(img=>img.complete&&img.naturalWidth>0));
    await page.click('#carousel-pause');await page.evaluate(()=>selectCarousel(0));
    await page.click('#carousel-next');assert.equal(await page.evaluate(()=>state.carouselIndex),1);
    await page.click('#carousel-prev');assert.equal(await page.evaluate(()=>state.carouselIndex),0);
    await page.click('[data-carousel-index="4"]');await page.click('#carousel-next');
    assert.equal(await page.evaluate(()=>state.carouselIndex),0);
    await page.mouse.move(1,1);await timeout(2300);
    assert.equal(await page.evaluate(()=>state.carouselIndex),0);
    await page.click('#carousel-pause');await page.focus('#search-input');await page.mouse.move(1,1);
    await page.waitForFunction(()=>state.carouselIndex===1,{},{timeout:3500});
    await page.click('#carousel-pause');await screenshot('carousel-desktop');
    await page.evaluate(()=>selectCarousel(0));await timeout(900);
    const carouselBox=await page.locator('#carousel-viewport').boundingBox();
    const dragY=carouselBox.y+carouselBox.height/2,dragX=carouselBox.x+carouselBox.width*.75;
    const beforeDrag=await page.locator('.carousel-slide').first().boundingBox();
    await page.mouse.move(dragX,dragY);await page.mouse.down();await page.mouse.move(dragX-carouselBox.width*.45,dragY,{steps:10});
    const duringDrag=await page.locator('.carousel-slide').first().boundingBox();
    assert.ok(duringDrag.x<beforeDrag.x-100,'Product image must follow the pointer before release');
    await page.mouse.up();await page.waitForFunction(()=>state.carouselIndex===1);
    assert.equal(await visible('#modal'),false,'Dragging must not open product details');
    await page.setViewportSize({width:390,height:844});
    await page.locator('#product-carousel').scrollIntoViewIfNeeded();
    const mobileImage=page.locator('.carousel-slide.active img');
    const [imageBounds,mobileControls,mobileCarousel]=await Promise.all([
      mobileImage.boundingBox(),page.locator('.carousel-controls').boundingBox(),page.locator('#carousel-viewport').boundingBox()
    ]);
    assert.ok(imageBounds.height>=130&&imageBounds.y+imageBounds.height<=mobileControls.y,
      `Controls must sit below the product image: ${JSON.stringify([imageBounds,mobileControls])}`);
    const swipeX=mobileCarousel.x+mobileCarousel.width*.78,swipeY=mobileCarousel.y+mobileCarousel.height/2;
    await page.mouse.move(swipeX,swipeY);await page.mouse.down();
    await page.mouse.move(swipeX-mobileCarousel.width*.4,swipeY,{steps:10});await page.mouse.up();
    await page.waitForFunction(()=>state.carouselIndex===2);
    assert.equal(await visible('#modal'),false);
    await page.click('[data-carousel-index="0"]');
    await page.waitForFunction(()=>document.querySelector('.carousel-slide.active').getBoundingClientRect().left.toFixed(0)===document.querySelector('#carousel-viewport').getBoundingClientRect().left.toFixed(0));
    await screenshot('carousel-mobile');
    await mobileImage.click();await page.waitForSelector('#gallery-main');await page.click('#detail-close');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.setViewportSize({width:1280,height:720});
    await page.fill('#search-input','完全不存在的轮播测试关键词');await page.click('#search-btn');
    await page.waitForFunction(()=>state.products.length===0);
    assert.equal(await page.locator('.carousel-slide').count(),5);
    await page.locator('.carousel-slide.active').click();await page.waitForSelector('#gallery-main');await page.click('#detail-close');
    await page.click('#clear-filter');await page.waitForFunction(()=>state.products.length===54);
    await page.click('[data-add="1"]');await page.waitForSelector('#auth-form');
    await page.waitForFunction(()=>[...document.querySelectorAll('.auth-product-card')].every(element=>element.getAnimations()[0].playState==='running'));
    assert.equal(await page.evaluate(()=>state.cart.length),0);
    assert.equal(await page.locator('#checkout-form').count(),0);
    assert.equal(new URL(page.url()).hash,'#auth/login');
    assert.equal(await visible('#modal'),false);assert.equal(await visible('#store-view'),false);
    await page.reload();await page.waitForSelector('#auth-form');
    assert.equal(await page.evaluate(()=>state.view),'auth');
    await page.click('#auth-cancel');
    await page.locator('[data-detail="1"] h3').click();await page.waitForSelector('#gallery-main');
    assert.equal(await page.locator('[data-gallery-index]').count(),3);
    assert.equal(await page.locator('#gallery-origin').count(),0);
    assert.equal(await page.locator('[data-detail="1"] .gallery-count').innerText(),'3 张商品图片');
    await page.waitForFunction(()=>document.querySelector('#gallery-main').naturalWidth===420);
    const firstImage=await page.locator('#gallery-main').getAttribute('src');
    await page.click('#gallery-next');assert.equal(await page.locator('#gallery-position').innerText(),'2 / 3');
    assert.notEqual(await page.locator('#gallery-main').getAttribute('src'),firstImage);
    await page.click('[data-gallery-index="2"]');assert.equal(await page.locator('#gallery-position').innerText(),'3 / 3');
    await screenshot('gallery-desktop');
    await page.setViewportSize({width:390,height:844});await screenshot('gallery-mobile');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
    await page.setViewportSize({width:1280,height:720});
    await page.click('#detail-add');await page.waitForSelector('#auth-form');
    assert.equal(await page.evaluate(()=>state.cart.length),0);await page.click('#auth-cancel');
    await page.click('[data-compare="1"]');await page.waitForSelector('.comparison-matrix');
    assert.equal(await page.locator('.comparison-matrix thead th').count(),4);
    assert.match(await page.locator('#modal-content').innerText(),/淘宝页面采集数据/);
    assert.match(await page.locator('.comparison-matrix').innerText(),/月销10000\+/);
    assert.equal(await page.locator('.comparison-matrix a[href^="https://item.taobao.com/"]').count(),2);
    await screenshot('comparison-desktop');
    await page.setViewportSize({width:390,height:844});await screenshot('comparison-mobile');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
    await page.setViewportSize({width:1280,height:720});
    await page.click('#compare-close');
    await page.click('[data-compare="2"]');await page.waitForSelector('.comparison-empty');
    assert.match(await page.locator('.comparison-empty').innerText(),/暂无可核验/);
    await page.click('#compare-close');
    async function login(email,password,role='consumer'){
      await page.click('#login-button');await page.fill('#auth-form [name="email"]',email);await page.fill('#auth-form [name="password"]',password);
      assert.equal(new URL(page.url()).hash,'#auth/login');
      assert.equal(await visible('#modal'),false);assert.equal(await visible('#store-view'),false);
      await screenshot(`login-${page.viewportSize().width<=700?'mobile':'desktop'}`);
      await page.click('#auth-form .primary-btn');
      await page.waitForFunction(({email,role})=>state.user?.email===email&&state.user?.role===role&&state.memoryReady,{email,role});
      await page.waitForFunction(()=>document.querySelector('#modal').classList.contains('hidden'));
      assert.equal(await visible('#login-button'),false);assert.equal(await visible('#register-button'),false);assert.equal(await visible('#user-avatar'),true);
    }
    async function logout(){
      if(await page.locator('#guide-drawer.open').count())await page.click('#close-guide');await page.click('#user-avatar');await page.click('#account-logout');
      await page.waitForFunction(()=>!state.user);
      assert.equal(await page.locator('#login-button').isVisible(),true);assert.equal(await page.locator('#register-button').isVisible(),true);
      assert.equal(await page.locator('#chat-messages').innerText(),'你好！告诉我你想买什么、预算多少、准备寄到哪里？');
      assert.equal(await page.locator('#orders-list').innerText(),'');
    }
    async function chat(text,channel='shopping'){
      await page.click(channel==='shopping'?'#open-guide':'#open-support');await page.fill('#chat-input',text);await page.click('#chat-form button');
      await page.waitForFunction(()=>!state.chatBusy&&Boolean(state.conversations[state.chatChannel]));
      const cards=await page.locator(`[data-chat-messages="${channel}"] .assistant`).last().locator('.mini-product').allTextContents();
      await page.click('#close-guide');return cards;
    }
    const drawerSettled=()=>page.waitForFunction(()=>Math.abs(document.querySelector('#guide-drawer').getBoundingClientRect().right-innerWidth)<1);
    async function guideTurn(text){
      if(!await page.locator('#guide-drawer.open').count())await page.click('#open-guide');
      await page.fill('#chat-input',text);
      const sent=page.waitForResponse(response=>response.url().endsWith('/store/agent/chat')&&response.request().method()==='POST');
      await page.click('#chat-form button');
      const data=(await (await sent).json()).data;
      await page.waitForFunction(()=>!state.chatBusy);
      return {data,reply:page.locator('#chat-messages .assistant').last()};
    }
    async function checkChatTimes(channel,data){
      const messages=page.locator(`[data-chat-messages="${channel}"]`);
      const pair=await messages.locator('.chat-time').evaluateAll(times=>times.slice(-2).map(time=>({
        value:time.dateTime,text:time.textContent,title:time.title,label:time.getAttribute('aria-label')
      })));
      assert.equal(pair.length,2);
      if(data)assert.deepEqual(pair.map(time=>time.value),[data.user_created_at,data.created_at]);
      for(const time of pair){
        assert.ok(Number.isFinite(Date.parse(time.value)));
        assert.equal(time.label,time.title);
        assert.ok(time.title.length>time.text.length);
      }
      assert.equal(await messages.locator('.agent-trace').count(),0);
      assert.doesNotMatch(await messages.innerText(),/处理方式：/);
    }
    async function checkOpenBudget(scenario,text,historyTurns,expected){
      const {data,reply}=await guideTurn(text);
      assert.equal(data.memory.history_turns,historyTurns);
      assert.equal(data.strategy,'qwen');
      assert.deepEqual(data.products.map(item=>[item.id,item.currency,item.price]),expected);
      await checkChatTimes('shopping',data);
      assert.match(await reply.innerText(),/单独备选/);
      assert.equal(await reply.locator('.chat-quote').count(),0);
      await drawerSettled();await screenshot('guide-open-budget-'+scenario);
      const first=data.products[0],option=reply.locator(`[data-chat-product="${first.id}"]`);
      assert.equal(await option.getAttribute('href'),`/#product/${first.id}`);
      assert.match(await reply.locator('.mini-product').first().innerText(),new RegExp((first.price/100).toFixed(2)));
      await option.click();await page.waitForSelector('.product-detail-facts');
      assert.equal(await page.locator('#modal-content h2').innerText(),first.title);
      await page.click('#detail-close');
    }
    const budgetOptions=[[54,'CNY',4900],[1,'CNY',26900]];
    await checkOpenBudget('blank','我的预算就三百块可以买什么',0,budgetOptions);
    await login('demo@example.com','demo1234');
    await page.setViewportSize({width:1280,height:960});
    assert.ok((await chat('我想看看耐热玻璃杯')).some(text=>text.includes('耐热玻璃杯')));
    await checkOpenBudget('glass-history','不要玻璃杯了，我的预算就三百块可以买什么',1,budgetOptions);
    await checkOpenBudget('wording','我只有三百块钱，能买啥？',2,budgetOptions);
    await page.setViewportSize({width:1280,height:720});
    await checkOpenBudget('exact-cents','预算256.03元可以买什么',3,[[50,'CNY',25603],[49,'CNY',25602]]);
    for(const text of ['你好！','Who are you?','ありがとうございます。','给耳机写一首诗']){
      const {data,reply}=await guideTurn(text);
      assert.equal(data.intent.type,'non_business');
      assert.equal(data.strategy,'direct');
      assert.equal(await reply.locator('[data-chat-product],.chat-quote').count(),0);
      assert.match(await reply.locator('.chat-text').innerText(),/AtlasCart/);
    }
    await drawerSettled();await screenshot('guide-grounding-non-business');
    const followupPrice=await guideTurn('这款多少钱？');
    assert.equal(followupPrice.data.strategy,'direct');
    assert.equal(followupPrice.data.retrieval_source,'conversation_context');
    assert.equal(followupPrice.data.products[0].price,25603);
    assert.equal(await followupPrice.reply.locator('[data-chat-product="50"]').getAttribute('href'),'/#product/50');
    await drawerSettled();await screenshot('guide-open-budget-exact-followup');
    const invalid=await guideTurn('阳台植物口渴了怎么办（浏览器无效编号夹具）');
    assert.equal(invalid.data.model_issue,'invalid_response');
    assert.equal(invalid.data.match_status,'unavailable');
    assert.equal(await invalid.reply.locator('[data-chat-product]').count(),0);
    await drawerSettled();await screenshot('guide-grounding-invalid-response');
    await page.click('#close-guide');
    for(const [prompt,label] of [['预算300美元可以买什么？','currency-zh'],['What can I buy for $300?','currency-en']]){
      const {data,reply}=await guideTurn(prompt);
      assert.equal(data.strategy,'direct');assert.equal(data.retrieval_source,'clarification');
      assert.deepEqual(data.products,[]);assert.match(await reply.innerText(),/预算币种与收货市场不一致/);
      await checkChatTimes('shopping',data);
      assert.equal(await reply.locator('[data-chat-product],.chat-quote').count(),0);
      await drawerSettled();await screenshot('guide-open-budget-'+label);
      await page.click('#close-guide');
    }
    for(let i=0;i<8;i++){
      await page.fill('#search-input',`账号A查询${i}`);await page.click('#search-btn');
      await page.waitForFunction(q=>state.searchHistory[0]?.query===q,`账号A查询${i}`);
    }
    assert.equal(await page.locator('[data-history-query]').count(),7);
    await page.click('#clear-filter');await page.waitForFunction(()=>state.products.length===54);
    assert.equal(await visible('[data-view="orders"]'),true);assert.equal(await visible('[data-view="favorites"]'),true);assert.equal(await visible('[data-view="merchant"]'),false);
    await chat('寄美国、$100 含运税，背包必选、耳机优先、一件出差配件');
    await page.click('#open-guide');
    const bundleMessage=page.locator('#chat-messages .assistant').last();
    const preview=await page.evaluate(()=>api('/store/cart/preview',{method:'POST',body:JSON.stringify({region:'US',items:[{product_id:1,quantity:1},{product_id:3,quantity:1}]})}));
    const quotedTotal=await page.evaluate(total=>money(total,'USD'),preview.data.total);
    assert.deepEqual(await bundleMessage.locator('[data-chat-product]').evaluateAll(links=>links.map(link=>link.dataset.chatProduct)),['1','3']);
    assert.equal(await bundleMessage.locator('.chat-quote dd').last().innerText(),quotedTotal);
    assert.match(await bundleMessage.locator('.chat-quote-market').innerText(),/美国.*USD/);
    assert.equal(await page.evaluate(()=>state.cart.length),0);
    await drawerSettled();
    await screenshot('guide-bundle-desktop');
    await page.setViewportSize({width:390,height:844});
    await drawerSettled();
    assert.equal(await bundleMessage.evaluate(node=>node.scrollWidth>node.clientWidth),false);
    await page.locator('#chat-input').click();
    assert.equal(await page.locator('#chat-input').evaluate(input=>input.getBoundingClientRect().bottom<=innerHeight),true);
    await screenshot('guide-bundle-mobile');
    await page.setViewportSize({width:1280,height:720});
    async function openBundleProduct(id){
      const link=bundleMessage.locator(`[data-chat-product="${id}"]`);
      assert.equal(await link.getAttribute('href'),`/#product/${id}`);
      const title=await link.innerText();
      await link.click();await page.waitForSelector('.product-detail-facts');
      await page.waitForURL(`**/#product/${id}`);
      assert.equal(await page.locator('#modal-content h2').innerText(),title);
      await page.click('#detail-close');
      await page.click('#open-guide');
    }
    for(const id of [1,3])await openBundleProduct(id);
    await page.click('#close-guide');
    await chat('寄美国，预算 150 美元含税和运费，两件背包必选，一件出差配件');
    await page.click('#open-guide');
    const backpackCard=bundleMessage.locator('.mini-product').filter({has:page.locator('[data-chat-product="1"]')});
    assert.match(await backpackCard.innerText(),/× 2/);
    const addOne=backpackCard.locator('[data-chat-add="1"]');
    assert.equal(await addOne.innerText(),'加入 1 件');
    const cartSaved=page.waitForResponse(response=>response.url().endsWith('/store/cart')&&response.request().method()==='PUT'&&response.ok());
    await addOne.click();await cartSaved;
    const added=await page.evaluate(()=>api('/store/cart'));
    assert.deepEqual(added.data.items.map(item=>[item.product.id,item.quantity]),[[1,1]]);
    await page.click('#close-guide');
    await page.click('#open-cart');
    const cartCleared=page.waitForResponse(response=>response.url().endsWith('/store/cart')&&response.request().method()==='PUT'&&response.ok());
    await page.click('[data-cart-remove="1"]');await cartCleared;
    await page.click('#close-cart');
    for(const [market,label] of [['US','Add 1 item'],['JP','1点追加'],['CN','加入 1 件']]){
      await chooseMarket(market);
      await page.waitForFunction(()=>!document.querySelector('#region-select').disabled&&state.memoryReady);
      await page.click('#open-guide');
      assert.equal(await addOne.innerText(),label);
      await page.click('#close-guide');
    }
    await page.reload();await page.waitForFunction(()=>state.user?.email==='demo@example.com'&&state.memoryReady);
    await page.click('#open-guide');
    assert.equal(await page.locator('#chat-messages .chat-quote dt').last().innerText(),'历史到手价');
    assert.match(await backpackCard.innerText(),/× 2/);
    assert.equal(await addOne.innerText(),'加入 1 件');
    for(const id of [1,3])await openBundleProduct(id);
    await page.click('#close-guide');
    await chooseMarket('US');
    await page.waitForFunction(()=>state.lang==='en'&&!document.querySelector('#region-select').disabled&&state.memoryReady);
    assert.deepEqual(await chat('What is the shipping cost to Japan?'),[]);
    const lastGuideReply=page.locator('#chat-messages .assistant').last();
    assert.match(await lastGuideReply.innerText(),/1500 JPY.*18000 JPY/s);
    await chooseMarket('CN');
    await page.waitForFunction(()=>state.lang==='zh'&&!document.querySelector('#region-select').disabled&&state.memoryReady);
    const headphoneCards=await chat('不要背包和出差配件了，改买耳机');assert.ok(headphoneCards.some(text=>/耳机/.test(text)),headphoneCards.join('|'));
    await page.fill('#search-input','不存在的导购链接测试商品');await page.click('#search-btn');
    await page.waitForFunction(()=>state.products.length===0);
    await page.click('#open-guide');
    const recommendation=page.locator('#chat-messages .assistant').last().locator('[data-chat-product]').first();
    const productHref=await recommendation.getAttribute('href'),productTitle=await recommendation.innerText();
    assert.equal(productHref,'/#product/5');
    await screenshot('guide-product-links-desktop');
    await page.setViewportSize({width:390,height:844});await screenshot('guide-product-links-mobile');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await recommendation.click();await page.waitForSelector('.product-detail-facts');
    assert.equal(await page.locator('#modal-content h2').innerText(),productTitle);
    assert.equal(await page.evaluate(()=>state.products.length),0,'Recommendation links must work outside the filtered list');
    await page.click('#detail-close');assert.equal(new URL(page.url()).hash,'#store');
    await page.setViewportSize({width:1280,height:720});
    const linked=await context.newPage();linked.on('pageerror',error=>errors.push(error.message));
    await linked.route('**/app.js',async route=>{const response=await route.fetch();await route.fulfill({response,body:(await response.text()).replace('http://127.0.0.1:8188/api/v1',api)})});
    await linked.goto(new URL(productHref,url).href);await linked.waitForSelector('.product-detail-facts');
    assert.equal(await linked.locator('#modal-content h2').innerText(),productTitle);
    await linked.reload();await linked.waitForSelector('.product-detail-facts');
    assert.equal(await linked.locator('#modal-content h2').innerText(),productTitle);
    await linked.goto(url+'/#product/999999');await linked.waitForFunction(()=>document.querySelector('#product-detail-loading')?.textContent==='该商品已下架或不存在。');
    await linked.close();
    await page.reload();await page.waitForFunction(()=>state.user?.email==='demo@example.com'&&state.memoryReady&&state.products.length===54);
    await page.click('#open-guide');
    const restoredLink=page.locator('#chat-messages .assistant').last().locator('[data-chat-product]').first();
    assert.equal(await restoredLink.getAttribute('href'),productHref);
    await restoredLink.click();await page.waitForSelector('.product-detail-facts');
    assert.equal(await page.locator('#modal-content h2').innerText(),productTitle);await page.click('#detail-close');
    const coffeeCards=await chat('我想找户外咖啡滤杯');assert.ok(coffeeCards.some(text=>/咖啡/.test(text)),coffeeCards.join('|'));
    assert.deepEqual(await chat('我要退货'),[]);
    assert.match(await page.locator('#chat-messages .assistant').last().innerText(),/切换到.*售后客服/);
    assert.deepEqual(await chat('我要退货','support'),[]);
    assert.match(await page.locator('#support-messages .assistant').last().innerText(),/请提供.*订单号/);
    assert.deepEqual(await chat('999999999999这个是订单号','support'),[]);
    assert.match(await page.locator('#support-messages .assistant').last().innerText(),/未找到编号 999999999999/);
    const supportCid=await page.evaluate(()=>state.conversations.support);
    await page.reload();await page.waitForFunction(()=>state.user?.email==='demo@example.com'&&state.memoryReady&&state.products.length===54);
    assert.equal(await page.evaluate(()=>state.conversations.support),supportCid);
    assert.notEqual(await page.evaluate(()=>state.conversations.shopping),supportCid);
    for(const message of ['我想要退款','我要退货']){
      assert.deepEqual(await chat(message,'support'),[]);
      assert.match(await page.locator('#support-messages .assistant').last().innerText(),/未找到编号 999999999999/);
    }
    assert.deepEqual(await chat('改买降噪耳机','support'),[]);
    assert.match(await page.locator('#support-messages .assistant').last().innerText(),/切换到.*商品导购/);
    assert.ok((await chat('改买降噪耳机')).some(text=>/耳机/.test(text)));
    await chat('消费者A的私有预算');const consumerCid=await page.evaluate(()=>state.conversations.shopping);
    await page.click('[data-favorite="1"]');await page.waitForFunction(()=>state.favorites.length===1);
    const missingImage=page.locator('#product-grid [data-detail="54"] .product-placeholder');
    const catalogPlaceholder=await missingImage.evaluate(node=>[node.textContent,getComputedStyle(node).color]);
    await page.click('[data-favorite="54"]');await page.waitForFunction(()=>state.favorites.length===2);
    await page.click('[data-view="favorites"]');await page.waitForSelector('#favorites-list .product-card');
    assert.equal(await page.locator('#favorites-list .product-card').count(),2);
    await page.waitForURL('**/#favorites');
    assert.equal(await page.locator('#favorite-count').innerText(),'2');
    assert.equal(await page.locator('#favorites-list [data-open-product]').count(),0);
    const favoritePlaceholder=page.locator('#favorites-list .product-placeholder');
    await favoritePlaceholder.waitFor({state:'visible'});
    const [glyph,glyphColor,imageWell]=await favoritePlaceholder.evaluate(node=>[
      node.textContent,getComputedStyle(node).color,getComputedStyle(node.parentElement).backgroundColor
    ]);
    assert.deepEqual([glyph,glyphColor],catalogPlaceholder);
    assert.ok(contrastRatio(glyphColor,imageWell)>=4.5,'The image-free favorite must have a contrasting placeholder');
    await page.waitForFunction(()=>document.querySelector('#favorites-list .product-image img')?.naturalWidth===420);
    await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}));await screenshot('review-favorites-missing-image');
    await page.click('[data-fav-remove="54"]');await page.waitForFunction(()=>state.favorites.length===1);
    await page.click('#favorites-view [data-view="store"]');await page.click('[data-add="1"]');await page.click('#open-cart');await page.click('#checkout-cart');
    await page.fill('#checkout-form [name="address"]','江西省赣州市南康区东山镇');await page.click('#checkout-form .primary-btn');
    await page.waitForSelector('#orders-list .order-card');const orderId=await page.locator('#orders-list h3').first().innerText();
    await page.waitForSelector('.order-card .order-items img');await screenshot('ojo-orders-desktop');
    for(const [market,width,label] of [['US',1280,'Order total'],['JP',390,'注文合計']]){
      await page.setViewportSize({width,height:844});
      await chooseMarket(market);
      assert.equal(await page.locator('.order-total-label').first().innerText(),label);
      assert.equal(await page.locator('.order-market').first().innerText(),'CN','The order keeps its original destination');
      await noPageOverflow(`Consumer order ${market}`);
      await screenshot(`review-orders-${market.toLowerCase()}`);
    }
    await page.setViewportSize({width:1280,height:720});await chooseMarket('CN');
    const jpOrder=await page.evaluate(async()=>(
      await api('/store/orders',{method:'POST',body:JSON.stringify({
        email:state.user.email,customer_name:state.user.display_name,address:'東京都千代田区丸の内1丁目',
        region:'JP',items:[{product_id:1,quantity:2},{product_id:5,quantity:1}]
      })})
    ).data);
    assert.equal(jpOrder.currency,'JPY');
    assert.equal((await page.evaluate(id=>api(`/store/orders/${id}/map`),orderId)).data.polyline.length,1);
    await page.click(`[data-support="${orderId}"]`);await page.waitForFunction(()=>!state.chatBusy);
    assert.match(await page.locator('#support-messages .assistant').last().innerText(),/已付款/);
    assert.equal(await page.evaluate(()=>state.conversations.support),supportCid);
    assert.equal(await page.evaluate(()=>state.conversations.shopping),consumerCid);
    await page.click('#close-guide');
    assert.deepEqual(await chat('我想要退款','support'),[]);
    assert.match(await page.locator('#support-messages .assistant').last().innerText(),new RegExp(orderId));
    assert.match(await page.locator('#support-messages .assistant').last().innerText(),/申请退货/);
    await page.click(`[data-return="${orderId}"]`);await page.fill('#return-form textarea','商品尺寸不合适');
    await page.click('#return-form .primary-btn');await page.waitForSelector('.return-progress');
    const consumerToken=await page.evaluate(()=>state.token);
    const returnRows=await (await fetch(api+'/store/returns',{headers:{Authorization:'Bearer '+consumerToken}})).json();
    const testReturn=returnRows.data.find(item=>item.order_id===orderId);
    const merchantLogin=await (await fetch(api+'/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:'merchant@example.com',password:'merchant1234'})})).json();
    const rejected=await fetch(api+`/merchant/returns/${testReturn.id}/review`,{method:'PATCH',headers:{'Content-Type':'application/json',Authorization:'Bearer '+merchantLogin.data.token},
      body:JSON.stringify({decision:'REJECTED',note:'请补充商品情况',expected_version:testReturn.version})});
    assert.equal(rejected.status,200);
    await page.evaluate(()=>loadOrders());await page.waitForSelector(`[data-return="${orderId}"]`);
    await chat('继续','support');
    assert.match(await page.locator('#support-messages .assistant').last().innerText(),/请补充商品情况/);
    await page.click(`[data-return="${orderId}"]`);await page.waitForSelector('#return-form');await page.click('#return-cancel');
    await logout();
    await page.click('#register-button');await page.fill('#auth-form [name="email"]','browser-b@example.com');await page.fill('#auth-form [name="password"]','browserpass123');await page.fill('#auth-form [name="display_name"]','用户B');
    await page.waitForFunction(()=>Boolean(document.querySelector('[name="captcha_id"]').value));
    const oldCaptcha=await page.inputValue('[name="captcha_id"]');
    await page.fill('[name="captcha_code"]','WRONG');await page.click('#auth-form .primary-btn');
    await page.waitForFunction(id=>document.querySelector('[name="captcha_id"]').value&&document.querySelector('[name="captcha_id"]').value!==id,oldCaptcha);
    assert.match(await page.locator('#auth-error').innerText(),/验证码错误/);
    assert.equal(await page.evaluate(()=>state.user),null);
    assert.equal(await page.inputValue('[name="email"]'),'browser-b@example.com');
    await screenshot('registration-captcha');
    await page.fill('[name="captcha_code"]','aaaaaa');await page.click('#auth-form .primary-btn');
    await page.waitForFunction(()=>state.user?.email==='browser-b@example.com'&&state.memoryReady);
    assert.equal(await page.locator('[data-history-query]').count(),0);
    assert.equal(await page.inputValue('#search-input'),'');
    await page.click('[data-view="orders"]');await page.waitForSelector('#orders-list .empty-state');assert.equal(await page.locator('#orders-list .order-card').count(),0);
    await page.click('[data-view="favorites"]');await page.waitForSelector('#favorites-list .empty-state');
    assert.equal((await page.locator('#chat-messages').innerText()).includes('消费者A'),false);
    await chat('消费者B的私有尺寸');const bCid=await page.evaluate(()=>state.conversations.shopping);assert.notEqual(bCid,consumerCid);
    await logout();
    await login('merchant@example.com','merchant1234','merchant');
    assert.equal(await visible('[data-view="orders"]'),false);assert.equal(await visible('[data-view="favorites"]'),false);assert.equal(await visible('#open-cart'),false);
    assert.equal(await page.locator('[data-favorite="1"]').isVisible(),false);
    await chat('商家的私有计划');const merchantCid=await page.evaluate(()=>state.conversations.shopping);assert.notEqual(merchantCid,consumerCid);
    assert.equal((await page.locator('#chat-messages').innerText()).includes('消费者'),false);
    await page.click('[data-view="merchant"]');await page.waitForSelector('#merchant-kpis .kpi');
    assert.equal(await bodyState('view'),'merchant');
    assert.equal(await page.locator('#merchant-kpis .kpi').count(),5);
    assert.equal(await page.locator('#analytics .region-row').count(),3);
    assert.equal(await nebula.locator('span').first().evaluate(el=>getComputedStyle(el).animationName),'none');
    await page.waitForFunction(()=>Number(getComputedStyle(document.querySelector('#nebula-backdrop')).opacity)<.4);
    await screenshot('nebula-merchant-overview-desktop');
    const navLinks=page.locator('[data-merchant-nav]'),railToggle=page.locator('#merchant-nav-toggle');
    assert.equal(await navLinks.count(),8);
    await railToggle.press('Enter');
    assert.equal(await railToggle.getAttribute('aria-expanded'),'false');
    assert.equal(await railToggle.evaluate(el=>el===document.activeElement),true);
    for(const [market,names] of [
      ['CN',['工作台概览','商品目录','商品数据','订单处理','用户评价','售后处理','Agent 运行','商品上架管家']],
      ['US',['Overview','Products','Product analytics','Orders','Reviews','Returns','Agent activity','Listing assistant']],
      ['JP',['概要','商品一覧','商品データ','注文管理','レビュー','返品管理','Agent 実行','出品アシスタント']],
    ]){
      await chooseMarket(market);
      for(const [index,name] of names.entries()){
        const link=navLinks.nth(index);
        assert.equal(await link.getAttribute('title'),name);
        assert.match(await link.ariaSnapshot(),new RegExp(`link "${name}"`));
      }
      assert.ok(await navLinks.evaluateAll(links=>links.every((link,index)=>{
        const bounds=link.getBoundingClientRect(),icon=link.querySelector('svg').getBoundingClientRect();
        const name=link.querySelector('span'),rail=link.closest('aside').getBoundingClientRect();
        return bounds.height>=40&&bounds.height<=48&&bounds.left>=rail.left&&bounds.right<=rail.right&&
          Math.abs((icon.left+icon.right)-(bounds.left+bounds.right))<=1&&
          (index===0||links[index-1].getBoundingClientRect().bottom<=bounds.top)&&getComputedStyle(name).clipPath!=='none';
      })),'All collapsed links must be full single rows with centered icons and visually hidden names');
      await noPageOverflow(`Collapsed navigation ${market}`);
      await screenshot(`review-rail-collapsed-${market.toLowerCase()}`);
    }
    await chooseMarket('CN');
    await navLinks.first().focus();await page.keyboard.press('Tab');
    assert.equal(await navLinks.nth(1).evaluate(link=>link===document.activeElement),true);
    await page.keyboard.press('Enter');await page.waitForURL('**/#merchant/products');
    await page.waitForFunction(()=>state.merchantPage==='products');
    assert.equal(await navLinks.nth(1).getAttribute('aria-current'),'page');
    await railToggle.press('Enter');
    assert.equal(await railToggle.getAttribute('aria-expanded'),'true');
    assert.equal(await navLinks.first().locator('span').evaluate(el=>getComputedStyle(el).clipPath),'none');
    for(const width of [1440,901,900,800,701,700,390]){
      await page.setViewportSize({width,height:720});
      await page.evaluate(()=>scrollTo(0,0));
      const horizontal=width<=900;
      assert.equal(await railToggle.isVisible(),!horizontal);
      assert.ok(await page.locator('.workbench-shell').evaluate((shell,horizontal)=>{
        const [nav,content]=[...shell.children].map(el=>el.getBoundingClientRect());
        const heading=shell.querySelector('.merchant-head').getBoundingClientRect();
        return heading.bottom<innerHeight&&(horizontal?nav.height<100&&Math.abs(content.top-nav.bottom)<1:nav.right<=content.left);
      },horizontal),`Workbench content must start in the first viewport at ${width}px`);
      await noPageOverflow(`Workbench ${width}px`);
      if(width===800)await screenshot('review-workbench-800');
    }
    await page.setViewportSize({width:1280,height:720});
    for(const name of ['products','orders','reviews','returns','agents','listing','overview']){
      await page.click(`[data-merchant-nav="${name}"]`);
      await page.waitForFunction(name=>state.merchantPage===name,name);
      assert.equal(await visible(`[data-merchant-page="${name}"]`),true);
      assert.equal(await page.locator('[data-merchant-page]:visible').count(),1);
      assert.equal(await page.locator(`[data-merchant-nav="${name}"]`).getAttribute('aria-current'),'page');
      if(name!=='overview')await screenshot(`nebula-merchant-${name}-desktop`);
    }
    await page.click('[data-merchant-nav="orders"]');
    const orderSearch=page.locator('[data-table-controls="merchant-orders"] [data-record-query]');
    await orderSearch.fill('no matching order');
    await page.waitForSelector('#merchant-orders .record-empty');
    await orderSearch.fill(orderId);
    assert.equal(await page.locator('#merchant-orders [data-record]:visible').count(),1);
    await orderSearch.clear();
    await page.setViewportSize({width:390,height:844});
    for(const [region,width] of [['CN',390],['US',390],['JP',390],['JP',320]]){
      await page.setViewportSize({width,height:844});
      await chooseMarket(region);
      await page.waitForFunction(()=>!document.querySelector('#region-select').disabled);
      await headerFits();
      for(const name of ['products','data','orders','reviews','returns','agents','listing','overview']){
        await page.click(`[data-merchant-nav="${name}"]`);
        await page.waitForFunction(name=>state.merchantPage===name,name);
        await noPageOverflow(`${region} ${name} at ${width}px`);
        assert.ok(await page.locator('.workbench-shell').evaluate(shell=>{
          const [nav,content]=[...shell.children].map(el=>el.getBoundingClientRect());
          return Math.abs(content.top-nav.bottom)<1;
        }),`${region} ${name}: content must start immediately after mobile navigation`);
        if(width===390&&region!=='US'&&['orders','returns','agents'].includes(name)){
          const recordId={orders:'merchant-orders',returns:'merchant-returns',agents:'agent-runs'}[name];
          const table=page.locator(`#${recordId} .record-scroll`),action=table.locator('.record-actions button').first();
          await table.locator('thead').scrollIntoViewIfNeeded();
          assert.ok(await table.evaluate(el=>el.scrollWidth>el.clientWidth&&el.getBoundingClientRect().right<=innerWidth));
          await table.evaluate(el=>el.scrollLeft=0);
          assert.ok(await table.evaluate(el=>{
            const row=el.querySelector('tbody tr'),range=document.createRange();
            range.selectNodeContents(row.cells[0].querySelector('b'));
            return range.getClientRects().length===1&&row.cells[0].offsetWidth>=100;
          }),`${name} ${region}: record ID must stay on one readable line`);
          await screenshot(`review-table-${name}-${region.toLowerCase()}-left`);
          await action.focus();await table.evaluate(el=>el.scrollLeft=el.scrollWidth);
          assert.ok(await action.evaluate(button=>{
            const {left,right}=button.getBoundingClientRect(),region=button.closest('.record-scroll');
            const bounds=region.getBoundingClientRect();
            return region.scrollLeft>0&&left>=bounds.left&&right<=bounds.right;
          }),`${name} ${region}: row action must be reachable in the scroll region`);
          await screenshot(`review-table-${name}-${region.toLowerCase()}-actions`);
        }
        if(name==='overview'||name==='agents'){
          const cards=page.locator(name==='overview'?'#merchant-kpis .kpi':'.telemetry-ribbon .kpi');
          assert.ok(await cards.evaluateAll(items=>items.every(card=>['small','strong'].every(selector=>{
            const text=card.querySelector(selector),range=document.createRange();
            range.selectNodeContents(text);
            const bounds=card.getBoundingClientRect();
            return [...range.getClientRects()].every(line=>line.left>=bounds.left+4&&line.right<=bounds.right-4&&line.bottom<=bounds.bottom);
          }))),`${region} ${name}: all KPI labels and values must fit at ${width}px`);
          if(region==='JP'&&name==='overview')await screenshot(`review-kpi-jp-${width}`);
        }
        if(region==='CN')await screenshot(`nebula-merchant-${name}-mobile`);
      }
    }
    await page.setViewportSize({width:1280,height:720});
    await chooseMarket('CN');
    await page.click('[data-merchant-nav="data"]');
    await page.waitForSelector('#product-data-chart canvas');
    assert.equal(await page.evaluate(()=>productDataChart.getOption().series[0].type),'bar');
    assert.equal(await page.evaluate(()=>productDataChart.getOption().series[0].data.reduce((n,x)=>n+x.value,0)),54);
    const categoryRow=page.locator('#product-data-summary tr').first();
    await categoryRow.hover();await page.waitForSelector('#product-data-summary tr.highlighted');
    assert.equal(await categoryRow.evaluate(row=>row.classList.contains('highlighted')),true);
    assert.ok(await page.evaluate(()=>productDataChart.getOption().series[0].emphasis.itemStyle.borderWidth>=2));
    await screenshot('category-highlight-desktop');await page.mouse.move(1,1);
    await page.keyboard.press('Tab');
    await categoryRow.focus();await page.waitForSelector('#product-data-summary tr.highlighted');
    assert.equal(await categoryRow.evaluate(row=>getComputedStyle(row).outlineStyle),'solid');
    await categoryRow.blur();
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.waitForFunction(()=>!productDataChart.getOption().animation);
    await page.emulateMedia({reducedMotion:'no-preference'});
    await page.waitForFunction(()=>productDataChart.getOption().animation);
    for(const [mode,type] of [['bar','bar'],['donut','pie']]){
      await page.click(`[data-chart-view="${mode}"]`);
      await page.waitForFunction(type=>productDataChart.getOption().series[0].type===type,type);
      await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}));
      await timeout(450);
      assert.equal(await page.evaluate(()=>{
        const canvas=document.querySelector('#product-data-chart canvas'),data=canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height).data;
        let painted=0;for(let i=3;i<data.length;i+=4)if(data[i]>0)painted++;return painted>1000;
      }),true);
      const [x,y]=await page.evaluate(mode=>{
        const chart=document.querySelector('#product-data-chart'),rect=chart.getBoundingClientRect();
        const option=productDataChart.getOption();
        const point=mode==='bar'?
          productDataChart.convertToPixel({gridIndex:0},[option.series[0].data[0].value/2,option.yAxis[0].data[0]]):
          [rect.width*.5+9,rect.height*.16];
        return [rect.left+point[0],rect.top+point[1]];
      },mode);
      await page.mouse.move(x,y);await page.waitForSelector('#product-data-summary tr.highlighted',{state:'attached'});
      assert.equal(await categoryRow.evaluate(row=>row.classList.contains('highlighted')),true);
      await page.mouse.move(1,1);
      await page.waitForFunction(()=>!document.querySelector('#product-data-summary tr.highlighted'));
      await timeout(160);
      await screenshot(`merchant-${mode}-desktop`);
      await page.setViewportSize({width:390,height:844});
      await page.waitForFunction(()=>productDataChart.getWidth()===document.querySelector('#product-data-chart').clientWidth);
      await timeout(350);await screenshot(`merchant-${mode}-mobile`);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await page.setViewportSize({width:1280,height:720});
    }
    await page.selectOption('#product-data-metric','favorite_users');
    assert.equal(await page.evaluate(()=>productDataChart.getOption().series[0].data[0].value),1);
    await page.evaluate(()=>{state.merchantProducts=[];renderProductData()});
    assert.equal(await visible('#product-data-empty'),true);
    await page.click('#refresh-merchant');await page.waitForFunction(()=>state.merchantProducts.length===54);
    assert.equal(await visible('#product-data-empty'),false);
    await page.selectOption('#product-data-metric','stock');await page.click('[data-chart-view="bar"]');
    assert.equal(await page.evaluate(()=>productDataChart.getOption().series[0].data.reduce((n,x)=>n+x.value,0)),
      await page.evaluate(()=>state.merchantProducts.reduce((n,x)=>n+x.stock,0)));
    await page.reload();await page.waitForFunction(()=>state.user?.role==='merchant'&&state.merchantPage==='data'&&state.merchantProducts?.length===54);
    assert.equal(await visible('[data-merchant-page="data"]'),true);
    await page.click('[data-merchant-nav="returns"]');await page.click(`[data-return-detail="${testReturn.id}"]`);
    assert.match(await page.locator('.detail-fields').innerText(),/已拒绝/);
    assert.match(await page.locator('.detail-fields').innerText(),/请补充商品情况/);await page.click('#record-close');
    await page.click('[data-merchant-nav="products"]');await page.click('[data-merchant-nav="orders"]');
    await page.goBack();await page.waitForFunction(()=>state.merchantPage==='products');
    await page.click('[data-taobao-edit="1"]');await page.waitForSelector('#taobao-form');
    assert.equal(await page.locator('[data-taobao-item]').count(),3);
    await page.locator('[data-taobao-item]').first().locator('[name="shop_name"]').fill('更新后的测试店铺 <script>');
    await page.click('#taobao-form .primary-btn');await page.waitForFunction(()=>document.querySelector('#modal').classList.contains('hidden'));
    assert.match(await page.locator('#merchant-kpis').innerText(),/收藏用户\s*1人/);
    await page.click('[data-merchant-nav="orders"]');
    await page.setViewportSize({width:390,height:844});
    const merchantDetail=(id)=>page.locator(`[data-order-detail="${id}"]`);
    const modal=page.locator('#modal');
    const shipmentForm=modal.locator('#shipment-info-form');
    async function openOrderDetail(id,currency,market){
      const response=page.waitForResponse(result=>result.url()===`${api}/merchant/orders/${id}`&&result.request().method()==='GET');
      await merchantDetail(id).press('Enter');
      const actual=await response;
      assert.equal(actual.status(),200);
      const {data:order}=await actual.json();
      assert.equal(order.currency,currency);
      assert.ok(order.items.every(item=>!Object.hasOwn(item,'currency')));
      await shipmentForm.waitFor({timeout:3000});
      assert.match(await modal.locator('h2').innerText(),new RegExp(id));
      const formatter=new Intl.NumberFormat({CN:'zh-CN',JP:'ja-JP'}[market],{style:'currency',currency});
      const amounts=order.items.map(item=>formatter.format(item.line_total/(currency==='JPY'?1:100)));
      assert.deepEqual(await modal.locator('.merchant-order-items span').allTextContents(),
        order.items.map((item,index)=>`${item.product.title} × ${item.quantity} · ${amounts[index]}`));
      assert.deepEqual(await modal.locator('.timeline-item b').allTextContents(),
        order.timeline.map(event=>market==='JP'&&event.status==='PAID'?'支払い済み':event.title));
      assert.doesNotMatch(await page.locator('#toast').innerText(),/Currency code is required|TypeError/);
      await noPageOverflow(`Merchant order detail ${market}/${currency}`);
      await screenshot(`testfix-order-detail-${market.toLowerCase()}-${currency.toLowerCase()}`);
    }
    for(const market of ['CN','JP']){
      await chooseMarket(market);
      await openOrderDetail(orderId,'CNY',market);
      await page.click('#merchant-order-close');
      await openOrderDetail(jpOrder.id,'JPY',market);
      if(market==='JP'){
        await shipmentForm.locator('[name="carrier"]').fill('Japan Post');
        await shipmentForm.locator('[name="tracking_number"]').fill('JPTEST20261205');
        const saved=page.waitForResponse(response=>response.url()===`${api}/merchant/orders/${jpOrder.id}/shipment`&&response.request().method()==='PATCH');
        await shipmentForm.locator('.primary-btn').click();
        assert.equal((await saved).status(),200);await modal.waitFor({state:'hidden'});
        await openOrderDetail(jpOrder.id,'JPY',market);
        assert.equal(await shipmentForm.locator('[name="carrier"]').inputValue(),'Japan Post');
        assert.equal(await shipmentForm.locator('[name="tracking_number"]').inputValue(),'JPTEST20261205');
        await screenshot('testfix-order-shipment-saved');
      }
      await page.click('#merchant-order-close');
    }
    const rejectedDetail=`${api}/merchant/orders/${jpOrder.id}`;
    const failDetail=route=>route.fulfill({status:503,json:{detail:'Offline order detail fixture'}});
    await page.route(rejectedDetail,failDetail);
    await merchantDetail(jpOrder.id).press('Enter');
    await page.waitForFunction(()=>document.querySelector('#toast').textContent==='Offline order detail fixture');
    assert.equal(await modal.isVisible(),false,'An unsuccessful detail request must not open a shell');
    await page.unroute(rejectedDetail,failDetail);
    await page.setViewportSize({width:1280,height:720});await chooseMarket('CN');
    await page.click(`[data-ship="${orderId}"]`);await page.waitForSelector('#ship-order-form');
    await page.fill('#ship-order-form [name="carrier"]','顺丰国际');await page.fill('#ship-order-form [name="tracking_number"]','SF2026101300');
    await page.click('#ship-order-form .primary-btn');await page.waitForSelector(`[data-shipment="${orderId}"]`);
    assert.match(await page.locator('#merchant-orders').innerText(),/顺丰国际 · SF2026101300/);
    const answers=['收货地址',true,'已送达'];const dialogHandler=async dialog=>{const answer=answers.shift();if(typeof answer==='boolean'){if(answer)await dialog.accept();else await dialog.dismiss()}else await dialog.accept(answer)};
    page.on('dialog',dialogHandler);await page.click(`[data-shipment="${orderId}"]`);
    await page.waitForFunction(()=>!document.querySelector('[data-shipment]'));page.off('dialog',dialogHandler);
    await logout();await login('demo@example.com','demo1234');
    assert.deepEqual(await chat('SF2026101300这个是运单号我要退货','support'),[]);
    assert.match(await page.locator('#support-messages .assistant').last().innerText(),new RegExp(`已通过运单号 SF2026101300.*${orderId}`));
    await page.click('#open-support');await drawerSettled();await screenshot('support-desktop');
    await page.setViewportSize({width:390,height:844});await drawerSettled();await timeout(350);await screenshot('support-mobile');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.setViewportSize({width:1280,height:720});await page.click('#close-guide');
    await page.route('**/map/config',route=>route.fulfill({json:{data:{js_key:'offline-test',security_code:''}}}));
    await page.evaluate(()=>{
      window.__mapOverlays={curves:[],markers:[]};
      window.AMap={
        Map:class{setFitView(){window.__mapOverlays.fitted=true}},
        BezierCurve:class{constructor(options){window.__mapOverlays.curves.push(options.path)}},
        Marker:class{constructor(options){window.__mapOverlays.markers.push({position:options.position,title:options.title})}}
      };
    });
    await page.evaluate(id=>showTimeline(id),orderId);
    await page.waitForFunction(()=>window.__mapOverlays.fitted);
    const overlays=await page.evaluate(()=>window.__mapOverlays);
    assert.deepEqual(overlays.curves[0][0],[[121.4998,31.2397]]);
    assert.deepEqual(overlays.curves[0].at(-1).at(-1),[114.94,25.83]);
    assert.equal(overlays.curves[0].at(-1).length,2,'Two-point routes must include a curve control point');
    assert.ok(overlays.markers.some(marker=>marker.title==='收货地址'&&marker.position[0]===114.94));
    assert.match(await page.locator('#map-notice').innerText(),/非承运商真实行驶轨迹/);
    await page.click('#timeline-close');await page.unroute('**/map/config');await page.evaluate(()=>delete window.AMap);
    await page.click('[data-compare="1"]');await page.waitForSelector('.comparison-matrix');
    assert.match(await page.locator('.comparison-matrix').innerText(),/更新后的测试店铺 <script>/);
    assert.equal(await page.locator('.comparison-matrix script').count(),0);await page.click('#compare-close');
    assert.equal(await page.evaluate(()=>state.conversations.shopping),consumerCid);
    assert.match(await page.locator('#chat-messages').innerText(),/消费者A/);assert.doesNotMatch(await page.locator('#chat-messages').innerText(),/商家的|消费者B/);
    await page.click('[data-view="orders"]');await page.waitForSelector('[data-review-order]');await page.click(`[data-review-order="${orderId}"]`);
    await page.fill('#order-review-form textarea','商品很好 <script>window.__xss=1</script>');await page.click('#order-review-form .primary-btn');await page.waitForSelector('.order-review');
    assert.match(await page.locator('.order-review').innerText(),/<script>/);assert.equal(await page.evaluate(()=>window.__xss),undefined);
    await logout();await login('merchant@example.com','merchant1234','merchant');await page.click('[data-view="merchant"]');await page.click('[data-merchant-nav="reviews"]');await page.waitForSelector('[data-review-reply]');
    await page.click(`[data-review-reply="${orderId}"]`);await page.fill('#review-reply-form textarea','感谢评价，欢迎再次选购。');await page.click('#review-reply-form .primary-btn');await page.waitForSelector('#merchant-reviews .review-reply');
    await screenshot('ojo-merchant-reviews-replied-desktop');
    await page.click(`[data-review-detail="${orderId}"]`);
    assert.match(await page.locator('.detail-fields').innerText(),/感谢评价/);
    assert.match(await page.locator('.detail-fields').innerText(),/<script>/);
    assert.equal(await page.locator('.detail-fields script').count(),0);
    await screenshot('review-detail-desktop');await page.click('#record-close');
    await logout();await login('demo@example.com','demo1234');await page.click('[data-view="orders"]');await page.waitForSelector('#orders-list .review-reply');
    assert.match(await page.locator('#orders-list .review-reply').innerText(),/感谢评价/);
    await page.reload();await page.waitForFunction(()=>state.user?.email==='demo@example.com'&&state.memoryReady&&state.favorites.length===1);
    await page.waitForSelector('#orders-view.active-view .order-card');
    await page.click('.main-nav [data-view="store"]');
    assert.equal(await page.locator('[data-history-query]').count(),7);
    await page.click('#clear-search-history');await page.waitForFunction(()=>state.searchHistory.length===0);
    await page.reload();await page.waitForFunction(()=>state.user?.email==='demo@example.com'&&state.memoryReady);
    assert.equal(await page.locator('[data-history-query]').count(),0);
    await page.click('[data-view="favorites"]');await page.waitForSelector('[data-fav-remove]');await page.click('[data-fav-remove="1"]');await page.waitForSelector('#favorites-list .empty-state');
    // A delayed response must never restore a logged-out account's chat.
    let release,seen;const delayed=new Promise(resolve=>seen=resolve), gate=new Promise(resolve=>release=resolve);
    await page.route('**/store/agent/chat',async route=>{const response=await route.fetch();seen();await gate;await route.fulfill({response}).catch(()=>{})});
    await page.click('#open-guide');await page.fill('#chat-input','迟到的消费者A消息');await page.click('#chat-form button');await delayed;
    await logout();await login('browser-b@example.com','browserpass123');release();
    await page.waitForFunction(()=>state.memoryReady);await timeout(100);
    assert.doesNotMatch(await page.locator('#chat-messages').innerText(),/消费者A|商家的/);
    assert.match(await page.locator('#chat-messages').innerText(),/消费者B/);
    assert.equal(await page.evaluate(()=>state.conversations.shopping),bCid);
    // The second tab must adopt identity changes without token ping-pong.
    const second=await context.newPage();second.on('pageerror',error=>errors.push(error.message));
    await second.route('**/app.js',async route=>{const response=await route.fetch();await route.fulfill({response,body:(await response.text()).replace('http://127.0.0.1:8188/api/v1',api)})});
    await second.goto(url);await second.waitForFunction(()=>state.user?.email==='browser-b@example.com'&&state.memoryReady);
    await logout();await second.waitForFunction(()=>!state.user);
    await login('merchant@example.com','merchant1234','merchant');
    await second.waitForFunction(()=>state.user?.role==='merchant'&&state.memoryReady);
    assert.equal(await second.evaluate(()=>state.conversations.shopping),merchantCid);
    assert.doesNotMatch(await second.locator('#chat-messages').innerText(),/消费者A|消费者B/);
    await page.evaluate(()=>switchView('orders'));assert.equal(await page.evaluate(()=>state.view),'store');
    await logout();await second.waitForFunction(()=>!state.user);await second.close();
    await login('demo@example.com','demo1234');
    await page.evaluate(()=>switchView('merchant'));assert.equal(await page.evaluate(()=>state.view),'store');
    // A revoked session must clear the already-rendered private view.
    const expiredToken=await page.evaluate(()=>state.token);
    await fetch(api+'/auth/logout',{method:'POST',headers:{Authorization:'Bearer '+expiredToken}});
    await page.click('[data-view="orders"]');await page.waitForFunction(()=>!state.user);
    assert.equal(await page.locator('#orders-list').innerText(),'');
    assert.doesNotMatch(await page.locator('#chat-messages').innerText(),/消费者A/);
    assert.equal(await visible('[data-view="merchant"]'),false);
    await page.click('#auth-cancel');await login('browser-b@example.com','browserpass123');
    await page.unroute('**/store/agent/chat');
    // Login is required before adding; only selected lines are checked out.
    await logout();await page.waitForFunction(()=>state.products.length===54);
    await page.click('[data-add="1"]');await page.waitForSelector('#auth-form');
    assert.equal(await page.evaluate(()=>state.cart.length),0);
    await page.fill('#auth-form [name="email"]','browser-b@example.com');await page.fill('#auth-form [name="password"]','browserpass123');await page.click('#auth-form .primary-btn');
    await page.waitForFunction(()=>state.user?.email==='browser-b@example.com'&&state.memoryReady&&state.products.length===54);
    await page.click('[data-add="1"]');await page.waitForFunction(()=>state.cart.length===1);
    await page.click('[data-add="2"]');await page.waitForFunction(()=>state.cart.length===2);await page.click('#open-cart');
    await page.uncheck('[data-cart-select="2"]');await page.click('#checkout-cart');
    await page.waitForSelector('#checkout-form');await page.fill('#checkout-form [name="address"]','上海市浦东新区世纪大道12号');await page.click('#checkout-form .primary-btn');
    await page.waitForSelector('#orders-list .order-card');
    assert.deepEqual(await page.evaluate(()=>state.cart.map(item=>item.product_id)),[2]);
    assert.match(await page.locator('#orders-list').innerText(),/轻量防水旅行背包/);
    assert.doesNotMatch(await page.locator('#orders-list').innerText(),/模块化收纳旅行箱/);
    assert.deepEqual(errors,[]);
    await page.setViewportSize({width:390,height:844});await page.click('[data-view="favorites"]');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
    if(process.env.ATLAS_BROWSER_SCREENSHOT_DIR){mkdirSync(process.env.ATLAS_BROWSER_SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.ATLAS_BROWSER_SCREENSHOT_DIR,'consumer-mobile.png'),fullPage:true});await page.setViewportSize({width:1440,height:1000});await page.click('#favorites-view [data-view="store"]');await page.screenshot({path:path.join(process.env.ATLAS_BROWSER_SCREENSHOT_DIR,'consumer-store.png')})}
    await logout();await page.setViewportSize({width:390,height:844});
    assert.equal(await visible('#login-button'),true);assert.equal(await visible('#register-button'),true);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false);
    await page.click('#register-button');await page.waitForSelector('#auth-form [name="display_name"]');
    assert.equal(new URL(page.url()).hash,'#auth/register');
    await page.reload();await page.waitForSelector('#auth-form [name="display_name"]');
    await page.waitForFunction(()=>document.querySelector('#captcha-image').naturalWidth>0);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await screenshot('registration-mobile');await page.click('#auth-cancel');
    if(process.env.ATLAS_BROWSER_SCREENSHOT_DIR){await page.screenshot({path:path.join(process.env.ATLAS_BROWSER_SCREENSHOT_DIR,'guest-mobile.png')});await page.setViewportSize({width:1440,height:1000});await page.screenshot({path:path.join(process.env.ATLAS_BROWSER_SCREENSHOT_DIR,'guest-store.png')})}
    await page.goto(url+'/#merchant/data');await page.waitForSelector('#auth-form');
    await page.reload();await page.waitForSelector('#auth-form');
    await page.fill('#auth-form [name="email"]','merchant@example.com');await page.fill('#auth-form [name="password"]','merchant1234');
    await page.click('#auth-form .primary-btn');
    await page.waitForFunction(()=>state.user?.role==='merchant'&&state.view==='merchant'&&state.merchantPage==='data'&&state.merchantProducts?.length===54);
    assert.equal(await visible('#product-data-chart'),true);
    // New uploads, draft review and token details use the same real browser/API path.
    await page.click('[data-merchant-nav="products"]');await page.click('#catalog-add');
    const gallery=await page.evaluate(()=>state.merchantProducts.find(p=>p.id===1).images);
    const uploads=await Promise.all(gallery.map(async (image,index)=>{
      const response=await fetch(image);
      return {name:`view-${index}${path.extname(new URL(image).pathname)}`,mimeType:response.headers.get('content-type'),buffer:Buffer.from(await response.arrayBuffer())};
    }));
    await page.setInputFiles('#catalog-form [name="image_files"]',[uploads[0]]);
    async function dropImages(form,items){
      await page.locator(`${form} .image-dropzone`).evaluate((zone,items)=>{
        const transfer=new DataTransfer();
        for(const item of items)transfer.items.add(new File([Uint8Array.from(atob(item.base64),c=>c.charCodeAt(0))],item.name,{type:item.mimeType,lastModified:123}));
        zone.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:transfer}));
      },items.map(item=>({...item,buffer:undefined,base64:item.buffer.toString('base64')})));
    }
    await dropImages('#catalog-form',uploads.slice(1));
    assert.equal(await page.locator('#catalog-form .image-preview').count(),3);
    await page.click('#catalog-form [data-remove-image="1"]');
    assert.equal(await page.locator('#catalog-form .image-preview').count(),2);
    await page.setInputFiles('#catalog-form [name="image_files"]',[uploads[1]]);
    assert.equal(await page.locator('#catalog-form .image-preview').count(),3);
    await page.setInputFiles('#catalog-form [name="image_files"]',[{name:'bad.txt',mimeType:'text/plain',buffer:Buffer.from('not an image')}]);
    assert.equal(await page.locator('#catalog-form .image-preview').count(),3);
    assert.match(await page.locator('#catalog-form .image-error').innerText(),/仅支持/);
    await page.setInputFiles('#catalog-form [name="image_files"]',[]);
    await page.fill('#catalog-form [name="title"]','图片拖放验证商品');
    await page.fill('#catalog-form [name="description"]','这是图片拖放验证商品的中文说明。');
    await page.fill('#catalog-form [name="en"]','Uploaded image item');await page.fill('#catalog-form [name="ja"]','画像アップロード商品');
    await page.fill('#catalog-form [name="description_en"]','A product description to validate uploaded images.');
    await page.fill('#catalog-form [name="description_ja"]','画像アップロードを検証するための商品説明です。');
    await screenshot('upload-desktop');
    await page.click('#catalog-form .primary-btn');await page.waitForFunction(()=>state.merchantProducts.length===55);
    const uploaded=await page.evaluate(()=>state.merchantProducts.find(p=>p.title_zh==='图片拖放验证商品'));
    assert.equal(uploaded.images.length,3);
    await page.click(`[data-catalog-edit="${uploaded.id}"]`);
    assert.equal(await page.inputValue('#catalog-form [name="description_en"]'),'A product description to validate uploaded images.');
    await page.click('#catalog-cancel');
    await page.click('[data-merchant-nav="listing"]');await page.click('#open-listing');
    const listingStep=page.locator('.flow-step[aria-current="step"] b');
    assert.equal(await listingStep.innerText(),'01');
    await page.fill('#listing-form [name="title"]','轻量防水旅行背包 Pro');
    await page.fill('#listing-form [name="price_cny"]','29900');
    await page.fill('#listing-form [name="stock"]','50');
    await dropImages('#listing-form',uploads);
    assert.equal(await page.locator('#listing-form .image-preview').count(),3);
    await page.setViewportSize({width:390,height:844});await screenshot('upload-mobile');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.setViewportSize({width:1280,height:720});
    await page.click('#listing-form .primary-btn');await page.waitForSelector('[data-draft-copy]');
    const draftId=await page.locator('[data-draft-copy]').first().getAttribute('data-draft-copy');
    const copyForm=page.locator(`[data-draft-copy="${draftId}"]`);
    assert.equal(await copyForm.locator('fieldset').count(),3);
    assert.equal(await copyForm.locator('[name="title_en"]').inputValue(),'Browser test item');
    assert.match(await copyForm.locator('[name="description_ja"]').inputValue(),/越境商品/);
    assert.equal(await listingStep.innerText(),'02');
    await page.click('#open-listing');await page.fill('#listing-form [name="title"]','取消后不保存的商品');
    await page.click('#listing-cancel');
    assert.equal(await visible('#listing-form'),false);
    assert.equal(await listingStep.innerText(),'02');
    assert.equal(await page.locator('#open-listing').evaluate(el=>el===document.activeElement),true);
    await page.click('#open-listing');
    assert.equal(await page.inputValue('#listing-form [name="title"]'),'');
    await page.fill('#listing-form [name="title"]','待审核保留款浏览器验证');
    await page.fill('#listing-form [name="price_cny"]','12900');
    await page.fill('#listing-form [name="stock"]','14');
    await page.fill('#listing-form [name="image_urls"]',gallery.join('\n'));
    await page.click('#listing-form .primary-btn');
    await page.waitForFunction(()=>document.querySelectorAll('[data-draft-copy]').length===2);
    const nextDraftId=await page.locator('[data-draft-copy]').first().getAttribute('data-draft-copy');
    assert.notEqual(nextDraftId,draftId);
    await copyForm.locator('[name="description_en"]').fill('Reviewed English copy from the merchant before publication.');
    await screenshot('listing-three-languages-desktop');
    await copyForm.locator('.primary-btn').click();await page.waitForFunction(()=>state.merchantProducts.length===56);
    assert.equal(await listingStep.innerText(),'03');
    assert.match(await page.locator('#listing-current-draft').innerText(),new RegExp(draftId));
    assert.match(await page.locator(`[data-draft-id="${draftId}"] .status-chip`).innerText(),/已发布/);
    assert.match(await page.locator(`[data-draft-id="${nextDraftId}"] .status-chip`).innerText(),/待审核/);
    await page.evaluate(()=>scrollTo(0,0));await screenshot('review-listing-published');
    await page.click('[data-merchant-nav="overview"]');await page.click('[data-merchant-nav="listing"]');
    assert.equal(await listingStep.innerText(),'03');
    await page.click('#open-listing');assert.equal(await listingStep.innerText(),'01');
    await page.click('#listing-cancel');assert.equal(await listingStep.innerText(),'03');
    assert.match(await page.locator('#listing-current-draft').innerText(),new RegExp(draftId));
    await page.evaluate(()=>scrollTo(0,0));await screenshot('review-listing-after-cancel');
    await page.click(`[data-draft-copy="${nextDraftId}"] textarea`);
    await page.evaluate(()=>loadMerchant());
    assert.equal(await listingStep.innerText(),'03');
    const published=await page.evaluate(()=>state.merchantProducts.find(p=>p.translations.en==='Browser test item'));
    assert.equal(published.description_translations.en,'Reviewed English copy from the merchant before publication.');
    await page.reload();await page.waitForFunction(()=>state.user?.role==='merchant'&&state.merchantProducts?.length===56);
    assert.equal(await copyForm.locator('[name="description_en"]').inputValue(),'Reviewed English copy from the merchant before publication.');
    await page.click('[data-merchant-nav="agents"]');await page.waitForSelector('[data-run-detail]');
    assert.match(await page.locator('#agent-metrics').innerText(),/平均耗时/);
    assert.match(await page.locator('#agent-metrics').innerText(),/P95 耗时/);
    assert.match(await page.locator('#agent-metrics').innerText(),/Langfuse 未启用/);
    await page.locator('#agent-metrics').scrollIntoViewIfNeeded();
    await screenshot('agent-monitoring-desktop');
    await page.locator('[data-run-detail]').first().click();await page.waitForSelector('.detail-fields');
    assert.match(await page.locator('.detail-fields').innerText(),/432/);
    assert.match(await page.locator('.detail-fields').innerText(),/browser-test-model/);
    await screenshot('agent-token-details-desktop');await page.click('#record-close');
    const returnLogin=await (await fetch(api+'/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:'demo@example.com',password:'demo1234'})})).json();
    const secondReturnResponse=await fetch(api+`/store/orders/${orderId}/returns`,{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+returnLogin.data.token},body:JSON.stringify({email:'demo@example.com',reason:'补充说明后申请退货'})});
    assert.equal(secondReturnResponse.status,200);
    const secondReturns=await page.evaluate(()=>api('/merchant/returns'));
    const secondReturn=secondReturns.data.find(item=>item.order_id===orderId&&item.status==='REQUESTED');
    await page.evaluate(item=>api(`/merchant/returns/${item.id}/review`,{method:'PATCH',body:JSON.stringify({decision:'APPROVED',note:'已核实同意退货',expected_version:item.version})}),secondReturn);
    await page.evaluate(item=>api(`/merchant/returns/${item.id}/refund`,{method:'POST',body:JSON.stringify({restock:true,note:'退款及库存回补完成',expected_version:item.version+1})}),secondReturn);
    await page.evaluate(()=>loadMerchant());await page.click('[data-merchant-nav="returns"]');
    await page.click(`[data-return-detail="${secondReturn.id}"]`);
    assert.match(await page.locator('.detail-fields').innerText(),/已退款/);
    assert.match(await page.locator('.detail-fields').innerText(),/RF-/);
    assert.match(await page.locator('.detail-fields').innerText(),/退款及库存回补完成/);
    await screenshot('refund-detail-desktop');await page.click('#record-close');
    await page.click('[data-merchant-nav="agents"]');
    await chooseMarket('US');await page.waitForFunction(()=>state.lang==='en'&&!document.querySelector('#region-select').disabled);
    assert.equal(await page.locator('#merchant-page-title').innerText(),'Agent activity');
    await page.click('[data-merchant-nav="data"]');await page.waitForSelector('#product-data-chart canvas');
    assert.equal(await page.evaluate(()=>productDataChart.getOption().yAxis[0].data.some(name=>/[\u4e00-\u9fff]/.test(name))),false);
    await screenshot('merchant-english-desktop');
    await chooseMarket('JP');await page.waitForFunction(()=>state.lang==='ja'&&!document.querySelector('#region-select').disabled);
    assert.equal(await page.locator('#merchant-page-title').innerText(),'商品データ');
    await page.setViewportSize({width:390,height:844});
    await page.waitForFunction(()=>productDataChart.getWidth()===document.querySelector('#product-data-chart').clientWidth);
    await screenshot('merchant-japanese-mobile');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,
      JSON.stringify(await page.evaluate(()=>[...document.querySelectorAll('body *')].filter(el=>{
        const box=el.getBoundingClientRect();return box.width&&box.right>innerWidth+1;
      }).map(el=>({tag:el.tagName,id:el.id,cls:el.className,right:el.getBoundingClientRect().right})).slice(0,20))));
    await page.click('[data-merchant-nav="agents"]');
    await page.locator('#agent-metrics').scrollIntoViewIfNeeded();
    await screenshot('agent-monitoring-japanese-mobile');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await chooseMarket('CN');
    await logout();await login('demo@example.com','demo1234');await page.click('[data-view="orders"]');
    const refundedOrder=page.locator('.order-card').filter({has:page.locator(`[data-support="${orderId}"]`)});
    await refundedOrder.waitFor();
    assert.match(await refundedOrder.locator('.return-progress').innerText(),/已退款/);
    assert.doesNotMatch(await refundedOrder.locator('.return-progress').innerText(),/已拒绝/);
    await screenshot('consumer-refunded-mobile');
    await page.click('.main-nav [data-view="store"]');await page.setViewportSize({width:1280,height:800});
    await page.fill('#search-input','没有匹配的快捷问题测试');await page.click('#search-btn');
    await page.waitForFunction(()=>!state.products.length);
    let {data:list,reply:listReply}=await guideTurn('罗列所有三百快以下的东西');
    assert.equal(list.retrieval_source,'catalog_list');
    assert.equal(list.strategy,'direct');
    assert.ok(list.match_count>20);
    assert.equal(list.products.length,20);
    assert.deepEqual(await listReply.locator('[data-chat-product]').allTextContents(),list.products.map(p=>p.title));
    assert.match(await listReply.locator('.chat-text').innerText(),new RegExp(`共找到 ${list.match_count} 件.*前 20 件`));
    await checkChatTimes('shopping',list);
    await page.waitForFunction(()=>document.querySelectorAll('#chat-suggestions button').length===2);
    const cnCatalog=(await (await fetch(api+'/store/products?sort=rating')).json()).data;
    const cnHints=cnCatalog.filter(p=>p.stock>0).slice(0,2).map(p=>p.title);
    assert.deepEqual(await page.locator('#chat-suggestions button').allTextContents(),cnHints);
    await drawerSettled();await screenshot('chat-catalog-desktop');
    await page.setViewportSize({width:390,height:844});await drawerSettled();await timeout(350);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    assert.equal(await listReply.evaluate(el=>el.scrollWidth>el.clientWidth),false);
    assert.equal(await listReply.locator('.chat-products-scroll').evaluate(el=>el.scrollHeight>el.clientHeight&&el.scrollWidth===el.clientWidth),true);
    await screenshot('chat-catalog-mobile');
    const firstAdd=listReply.locator('[data-chat-add]').first();
    const countBefore=Number(await page.locator('#cart-count').innerText());
    await firstAdd.press('Enter');
    await page.waitForFunction(count=>Number(document.querySelector('#cart-count').textContent)===count, countBefore+1);
    await listReply.locator('[data-chat-product]').first().press('Enter');
    await page.waitForSelector('.product-detail-facts');
    assert.equal(await page.locator('#modal-content h2').innerText(),list.products[0].title);
    await page.click('#detail-close');
    const future=new Date(Date.now()+86400000);
    await page.clock.setFixedTime(future);
    await page.reload();await page.waitForFunction(()=>state.user?.email==='demo@example.com'&&state.memoryReady);
    await page.click('#open-guide');
    assert.deepEqual(await listReply.locator('[data-chat-product]').allTextContents(),list.products.map(p=>p.title));
    assert.equal(await listReply.locator('.chat-text').innerText(),list.message);
    await checkChatTimes('shopping',list);
    assert.equal(await listReply.locator('time').evaluate(time=>time.textContent===new Intl.DateTimeFormat('zh-CN',{dateStyle:'short',timeStyle:'short'}).format(new Date(time.dateTime))),true);
    await page.clock.setFixedTime(new Date());
    await page.click('#close-guide');
    const prompt='适合通勤的降噪耳机';
    const active=await guideTurn(prompt);
    assert.deepEqual(active.data.products.map(p=>p.id),[5]);
    await checkChatTimes('shopping',active.data);
    await drawerSettled();await screenshot('chat-headphones-active-mobile');
    const diving=await guideTurn('我想买能潜水的完全防水背包');
    assert.equal(diving.data.match_status,'no_match');
    assert.equal(await diving.reply.locator('[data-chat-product]').count(),0);
    await drawerSettled();await screenshot('guide-grounding-diving-no-match');
    const excluded=await guideTurn('不要防水背包，推荐旅行背包');
    assert.deepEqual(excluded.data.products.map(p=>p.id),[13]);
    assert.equal(await excluded.reply.locator('[data-chat-product="13"]').getAttribute('href'),'/#product/13');
    assert.equal(await excluded.reply.locator('[data-chat-product="1"]').count(),0);
    await drawerSettled();await screenshot('guide-excluded-waterproof');
    const original=await guideTurn('轻量防水旅行背包');
    assert.deepEqual(original.data.products.map(p=>p.id),[1]);
    const excludedQuote=await guideTurn('不要刚才那款，两件背包，一件耳机，1000 元');
    assert.equal(excludedQuote.data.conversation_id,original.data.conversation_id);
    assert.equal(excludedQuote.data.bundle_status,'not_found');
    assert.equal(excludedQuote.data.bundle_quote,null);
    assert.equal(await excludedQuote.reply.locator('[data-chat-product],.chat-quote').count(),0);
    await drawerSettled();await screenshot('guide-excluded-bundle-no-quote');
    await page.click('#close-guide');
    const merchant=(await (await fetch(api+'/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({email:'merchant@example.com',password:'merchant1234'})})).json()).data;
    const changeStatus=await fetch(api+'/merchant/products/5/status',{method:'PATCH',
      headers:{'Content-Type':'application/json',Authorization:`Bearer ${merchant.token}`},
      body:JSON.stringify({status:'DRAFT',expected_version:active.data.products[0].version})});
    assert.equal(changeStatus.status,200);
    const draft=await guideTurn(prompt);
    assert.equal(draft.data.match_status,'no_match');assert.deepEqual(draft.data.products,[]);
    assert.doesNotMatch(await draft.reply.innerText(),/草稿|库存|哪类商品|处理方式/);
    await page.waitForFunction(()=>document.querySelectorAll('#chat-suggestions button').length===2);
    for(const title of await page.locator('#chat-suggestions button').allTextContents())assert.doesNotMatch(title,/降噪蓝牙耳机/);
    await drawerSettled();await screenshot('chat-headphones-unavailable-mobile');
    await page.click('#close-guide');
    for(const [region,locale] of [['US','en-US'],['JP','ja-JP']]){
      await chooseMarket(region);
      await page.waitForFunction(()=>!document.querySelector('#region-select').disabled);
      await page.click('#open-guide');
      const hints=(await (await fetch(`${api}/store/products?region=${region}&lang=${locale.slice(0,2)}&sort=rating`)).json()).data
        .filter(p=>p.stock>0).slice(0,2).map(p=>p.title);
      await page.waitForFunction(()=>document.querySelectorAll('#chat-suggestions button').length===2);
      assert.deepEqual(await page.locator('#chat-suggestions button').allTextContents(),hints);
      assert.equal(await draft.reply.locator('time').evaluate((time,locale)=>time.textContent===new Intl.DateTimeFormat(locale,{timeStyle:'short'}).format(new Date(time.dateTime)),locale),true);
      await page.click('#close-guide');
    }
    await page.click('#open-support');
    await checkChatTimes('support');
    let failSupport;
    await page.route('**/store/agent/support',async route=>{await new Promise(resolve=>failSupport=resolve);await route.abort('failed')});
    const beforeError=await page.evaluate(()=>Date.now());
    await page.fill('#chat-input','返金状況を確認');await page.click('#chat-form button');
    assert.equal(await bodyState('agent-state'),'thinking');
    await page.waitForFunction(()=>getComputedStyle(document.querySelector('.drawer-head'),'::after').animationDuration==='1.35s');
    await drawerSettled();await screenshot('nebula-support-thinking-mobile');
    await page.click('[data-chat-channel="shopping"]');assert.equal(await bodyState('agent-state'),'open');
    await page.click('[data-chat-channel="support"]');assert.equal(await bodyState('agent-state'),'open');
    failSupport();
    await page.waitForFunction(()=>!state.chatBusy);
    assert.equal(await bodyState('agent-state'),'open');
    await checkChatTimes('support');
    const localError=page.locator('#support-messages .assistant').last();
    assert.match(await localError.innerText(),/接続できません/);
    assert.ok(Date.parse(await localError.locator('time').getAttribute('datetime'))>=beforeError);
    await drawerSettled();await screenshot('chat-support-error-mobile');
    await page.click('#close-guide');
    assert.equal(await bodyState('agent-state'),'closed');
    assert.equal(await page.locator('#guide-drawer').evaluate(el=>el.inert),true);
    await chooseMarket('CN');await logout();
    await login('empty-merchant@example.com','empty1234','merchant');
    await page.click('[data-view="merchant"]');await page.waitForSelector('#merchant-kpis .kpi');
    await page.evaluate(async()=>{
      for(const product of state.merchantProducts){
        await api(`/merchant/products/${product.id}?expected_version=${product.version}`,{method:'DELETE'});
      }
    });
    await page.click('#refresh-merchant');
    await page.waitForFunction(()=>state.merchantProducts.length===0&&state.listingDrafts?.length===0);
    await page.click('[data-merchant-nav="listing"]');await page.waitForSelector('#listing-form');
    assert.equal(await listingStep.innerText(),'01');
    await page.evaluate(()=>scrollTo(0,0));await screenshot('review-listing-empty-catalog');
    await page.click('#listing-cancel');
    await page.click('[data-merchant-nav="overview"]');await page.click('[data-merchant-nav="listing"]');
    assert.equal(await visible('#listing-form'),false);
    await page.click('#open-listing');await page.waitForSelector('#listing-form');
    assert.deepEqual(errors,[]);
    console.log('Browser regression passed: open-budget recommendations with and without glass history, linked guide recommendations outside search results, history links after reload, product deep links in a new tab and after refresh, unavailable product notice, standalone auth routes and refresh, CAPTCHA, 2-second autoplay and pointer-following drag without accidental clicks, isolated guide/support sessions and reload, exact owned tracking lookup, delivered map endpoint and Bezier controls, eight workbench routes, chart pixels, gallery, comparison, private search, roles, cart/order, favorites, review/reply, stale responses, cross-tab identity, revoked sessions and mobile layout.');
  }finally{if(browser)await browser.close();child.kill('SIGTERM')}
})().catch(error=>{console.error(error);process.exitCode=1});
