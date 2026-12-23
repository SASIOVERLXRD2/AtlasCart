# AtlasCart：应用 Agent 的跨境电商平台

这是毕业设计《应用 Agent 的跨境电商平台设计与实现》的本地演示实现。当前版本包含登录注册鉴权、商品目录管理、商品图片画廊、持久化购物车与订单用户关联、商品收藏、订单评价与商家回复、商品对比、按账号隔离的最近七次搜索、商家物流节点控制、可扩展类目树、账号级导购长久记忆、售后退款、个性化行为推荐、导购 Agent、客服 Agent、Agent 反馈、商家评估指标、并发测试和性能基准。

## 运行环境

- Python 3.10+（Langfuse SDK 要求）
- 已安装 `requirements.txt` 中的依赖（含 `captcha` 与 Pillow，用于注册图形验证码）
- Node.js 用于前端语法检查和可选浏览器回归，应用运行不需要前端构建

## 启动

### macOS

在 macOS 的 Finder 中双击项目根目录的 `一键启动前后端.command`，服务就绪后会自动打开 <http://localhost:5166>。请保持终端窗口打开，结束时在该窗口按 Ctrl+C 停止本次启动的服务。

该入口直接调用 `start.command`，也可以在终端执行：

```bash
./start.command
```

### Windows

在 Windows 文件资源管理器中双击项目根目录的 `一键启动前后端.bat`，服务就绪后会自动打开 <http://localhost:5166>。请保持命令行窗口打开，结束时在该窗口按 Ctrl+C 停止本次启动的服务。

该入口直接调用 `start.bat`（内部使用 PowerShell 执行 `start.ps1`），也可以在命令提示符或 PowerShell 中执行：

```powershell
.\start.bat
# 或直接执行 PowerShell 脚本
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
```

### 启动行为与环境变量

脚本固定使用前端 5166 和后端 8188。检测到当前版本的 AtlasCart 服务时直接复用，检测到旧版本时尝试重启已识别的项目进程，遇到其他服务占用端口时会提示并退出。默认浏览器打开的网址带有时间戳参数，以避免使用旧缓存。任一服务意外退出时，脚本会清理本次启动的另一服务。日志保存在 `.logs/backend.log` 和 `.logs/frontend.log`。

自动化测试或不希望打开浏览器时可设置 `ATLAS_SKIP_BROWSER=1`：

```bash
# macOS / Linux
ATLAS_SKIP_BROWSER=1 ./start.command
```

```powershell
# Windows PowerShell
$env:ATLAS_SKIP_BROWSER="1"; .\start.bat
```

脚本在 macOS 上优先使用 `.venv/bin/python`（否则 `python3`），在 Windows 上优先使用 `.venv\Scripts\python.exe`（否则依次检测 `python`、`py -3`、`python3`）。也可通过 `PYTHON` 环境变量指定解释器（macOS：`PYTHON=/绝对路径/python ./start.command`；Windows PowerShell：`$env:PYTHON="C:\路径\python.exe"; .\start.bat`）。

手动分别启动两个服务：

```bash
# macOS / Linux
python3 -m uvicorn backend.app:app --host 0.0.0.0 --port 8188
python3 frontend/serve.py
```

```powershell
# Windows PowerShell
python -m uvicorn backend.app:app --host 0.0.0.0 --port 8188
python frontend/serve.py
```

访问 <http://localhost:5166>；后端健康检查为 <http://127.0.0.1:8188/api/v1/health>。前端 API 固定连接后端实际监听的 `127.0.0.1:8188`。

首次启动会在 `data/shop.db` 创建 SQLite 数据库和演示商品。数据库只用于本地演示，包含本地账号、订单和导购会话记录；不接入真实支付或承运商物流。

## 已实现功能

- 消费者端：商品检索、分类筛选、评分/价格排序、中英日标题及描述。顶部目的地选择同步切换固定界面语言、币种、商品内容和打开的详情/报价，CN→中文/CNY、US→英文/USD、JP→日文/JPY；用户填写的表单、历史订单快照、评价和对话正文保留原文。
- 账号鉴权：未登录时右上角“登录”和“注册”分别进入独立页面 `#auth/login`、`#auth/register`，支持直接访问、刷新和浏览器返回。账号页采用航线、三张本地商品展示卡与单列表单；展示动画可暂停，离开页面或切到后台自动暂停，减少动态效果时静止。支持密码显隐、提交加载状态及三语切换。注册要求填写服务端生成的六位图形验证码，可刷新，五分钟有效，每张图片只允许一次提交，错误后自动换图且保留其他表单信息。登录后显示账号头像，可查看身份并退出。消费者与商家角色隔离，订单和商家工作台接口均要求鉴权。图形验证码不验证邮箱归属，不发送短信或邮件。设计、素材与验证见[登录注册界面设计](docs/登录注册界面设计.md)。
- 首页轮播：独立于搜索和分类筛选，从当前目的地在售、有库存且有图片的商品中选取五件展示；图片不足五件时只展示已有图片，不虚构商品。通过本地 Embla 8.6.0 平滑滑动，每两秒自动切换，鼠标按住左右拖动或触摸滑动时图片跟随位移，松开吸附且不误开详情；支持前后切换、圆点选图、暂停及打开商品详情。悬停、键盘焦点、离开首页或切换到后台标签页时暂停，系统减少动态效果时关闭自动播放。
- 页面权限：消费者可访问商品导购首页、我的订单和我的收藏；商家可访问商品导购首页和工作台。商家页面不提供加购、结算或收藏入口；匿名访客可浏览和导购，加购、购物车、订单、收藏和后台需要相应角色。退出、账号切换、令牌失效和跨标签页身份变化均清空私有界面并阻止旧请求回写。
- 购物链路：加入购物车、到手价明细、模拟下单、订单列表、订单状态展示。
- 商品浏览：商品详情提供大图、缩略图及前后切换；新商品发布必须提供至少三张不重复的图片。在售商品修改图片也受此约束。历史演示商品缺少实拍图时显示缺图说明，需由商家补充。默认对比淘宝 / 天猫相似商品采集记录：人民币价格 ±30%、最近七天、同销量口径内按页面显示销量下限排序，展示规格、价格条件、店铺、来源链接和采集时间；无合适记录时显示空状态。商家目录提供“淘宝对比”采集记录入口。
- 搜索记录：消费者登录后自动保存最近七次搜索，记录按用户隔离并可从搜索框下方再次使用或清空。相同关键词忽略大小写、去除多余空白后去重并移至最前；匿名和商家搜索不保存。
- 商品收藏：消费者可从商品卡片收藏或取消收藏；独立的 `#favorites` 页面展示收藏件数，支持加购和移除，商品详情仍从商城或已核验的导购链接进入。收藏按用户持久化，重复收藏不会重复计数；下架商品在收藏页保留状态提示，仍可取消收藏。
- 订单评价：消费者可对本人已完成订单提交一次 1–5 星评分和文字评价；商家在工作台查看商品快照和评价，发布一次回复。用户订单页展示评价和商家回复，重复提交返回冲突。
- 购物车与订单归属：登录消费者的购物车持久化到 SQLite，按用户隔离，刷新页面和重新登录可恢复；购物车支持数量增减、单行选择和全选，结算只提交已选商品，未选商品继续保留；下单成功在同一事务中清理已下单条目，订单按用户 ID 查询并保留商品快照。商品下架后读取购物车会清理失效明细并保留登录会话。
- 个性推荐：登录用户按本人浏览、加购、收藏和购买行为生成可解释推荐；匿名用户使用地区冷启动基线，并返回策略标识。
- Agent 评估：消费者可评价自己的导购/客服运行记录，商家工作台展示运行量、平均置信度、反馈评分、有帮助率和推荐行为转化指标。
- Langfuse 在线观测：导购、客服、上架分别生成 Agent 追踪，模型、检索及订单查询作为子观察记录；按用户及会话关联，携带本地提示词版本和应用版本。工作台展示平均/P95 耗时、模型失败、兜底次数、已报告 token 和未知用量记录。本人反馈同步为 Langfuse 数值/布尔评分；在线 LLM 评判由 Langfuse 原生评估器异步执行，采样及正文采集需显式开启。部署、权限、数据边界见 [Langfuse 追踪与监控](docs/Langfuse追踪与监控.md)。
- 客服与售后：商品导购和售后客服拥有独立入口、历史、会话 ID 与后端边界，跨类型会话返回 409；导购只处理选购，售后只处理订单、物流及退货退款，越界请求提示切换入口。客服精确匹配当前消费者的平台订单号或完整运单号，匹配后保存平台订单号；查不到时提示核对两种编号及位数，同一运单对应多个本人订单时要求明确选择，不猜测错号、不披露其他账号订单。订单卡片“联系客服”进入售后会话，追问及刷新保留当前业务与订单号。退货资格与提交接口复用同一规则，实际退货申请、商家审核、模拟退款及库存回补仍通过订单操作提交。
- 导购推荐：中英日的问候、身份、致谢、能力咨询和明确创作请求由本地说明导购职责，不调用模型、不推荐商品。购物先按本轮主题、在售库存、明确属性、排除条件和预算查目录；防泼水不证明防水或可潜水，但明确拒绝防水款时，标称防水的商品也会被排除。明确商品可直接查询，语义选品和开放预算由千问从本轮候选中返回严格结构化 ID；模型失败与确实无匹配分开显示。普通推荐最多 3 件，正文、卡片和 `/#product/{id}` 来自同一列表。“罗列所有三百块以下的东西”（也识别“三百快以下”）直接查询当前市场，给出总数并展示前 20 件。单品预算按最小货币单位核对，不含运税、不承诺合计价格。详见[导购接口](docs/账号隔离收藏与评价接口.md#导购与售后隔离)。
- 聊天消息：导购与售后的用户、助手消息均显示本地时间，当天只显示时间，较早消息加日期；完整时间可通过提示及辅助技术读取。实时与历史使用同一服务端时间，匿名导购也显示时间；网络失败等错误使用浏览器时间。运行策略、轨迹和编号保留在接口与商家观测中，不显示在聊天气泡。
- 跨境组单：在商品导购中输入“寄美国、$100 含运税，背包必选、耳机优先、一件出差配件”或“两件背包，一件耳机，500 元”。带预算的多件请求按整组到手价核验，单品查价、无预算的商品浏览和运费规则查询可离线使用。“不要刚才那款”只指向同一会话上一购物任务中唯一明确返回的商品；无法确定时请用户指定。排除商品不会进入组单检索或报价。服务端核验必选项、数量、在售、库存、预算和目的地后才显示组合与预计到手价。卡片按钮每次手动加入 1 件，数量可在购物车调整，结算时重新计价。运费插问保留组单任务，单独修改预算时需重述收货地和完整需求。模型不可用时显示本地模式。详见 [导购接口](docs/账号隔离收藏与评价接口.md#跨境组单)。
- 对话长久记忆：登录用户的会话按账号及 `shopping/support` 类型隔离存储和恢复，商家只使用导购。明确商品指代、比较或可解析的预算追问才沿用同会话任务，跳过问候等非业务回合并按本轮市场核验；独立提问不沿用旧偏好，历史原文不进入导购模型请求。原预算币种与当前市场不同时要求重述，本轮明确预算优先。升级自动拆分旧混合会话，不改原消息 ID 与正文。匿名导购只保留在当前页面；售后要求消费者登录，失效令牌不降级为匿名。商家看板不提供其他账号对话正文。
- 商家端：工作台概览、商品目录、商品数据、订单处理、用户评价、售后处理、Agent 运行和商品上架管家都支持 `#merchant/<页面名>` 直达与刷新。宽屏左侧导航可折叠为带名称提示的图标，900px 及以下使用横向导航。订单、售后和 Agent 运行表可在表格内横向滚动至操作列。
- 商品数据：基于完整未删除商品目录，按主类目统计商品数量、库存数量或商品收藏人数，支持平面图（柱状图）和环状图切换；悬停图表或统计表行会突出当前数据，附统计表和零数据提示。目录搜索、状态筛选不改变全量统计；商品编辑及状态操作后刷新数据。类目商品收藏人数为各商品收藏人数之和，不代表类目去重消费者人数。
- 商家端物流：商家可查看完整订单详情，维护承运商和运单号，编辑物流节点到达地点和时间；节点时间必须递增，订单送达后物流信息和节点均锁定，消费者时间线实时显示每个节点。
- 商品目录管理：商家可新增、编辑、删除（可恢复）、上架/下架商品，调整价格、库存、标签、英日标题和图片；版本号与事务校验避免旧页面覆盖新库存，已删除或未上架商品不会进入消费者报价和下单。
- 商品类目：通过 `/api/v1/catalog/categories` 提供女装、男装、鞋靴、箱包、手机数码、家居、美妆、食品、母婴、运动户外、旅行装备等主流类目及子类目。
- 演示商品：24 个主类目各追加 2 款，共新增 48 款，包含英日标题、价格和库存；新数据库共 54 款商品。升级数据库只执行一次追加，不覆盖原商品、库存、商家编辑或删除状态，重新启动不会重复补货。
- 上架管家：中文资料可取消，取消不生成草稿，并返回此前草稿的步骤。生成后可逐字段修改三语文案，步骤按这次生成或发布的草稿记录更新；已保存的草稿和发布结果刷新后仍可查看。无模型或输出不完整时明确标记本地基础草稿，缺译由商家补齐。
- 图片录入：手工新增/编辑与 AI 上新共用文件选择、拖入、多选追加、预览和移除；支持 PNG/JPEG/GIF/WebP，页面单张不超过 2MB，文件与地址合计最多 8 张，发布仍至少三张不同图片。
- 处理详情：评价回复后、售后审核/拒绝/退款后都保留详情入口，展示原内容、处理说明、时间及退款/回补信息。Agent 可查看导购、客服、上架运行步骤及模型实际返回的输入/输出/总 token；纯规则为 0，历史或未报告的用量标为未知。其他账号的聊天正文不公开。
- 响应式页面：桌面端网格、移动端单列布局、导购抽屉和结算弹窗。
- 第六阶段验收：覆盖交易边界、并发库存、重复审核、退款事务回滚、数据库迁移和浏览器流程；为事件、订单、售后、物流和 Agent 查询建立索引；基准数据和答辩脚本见 [第六阶段验收与论文材料](docs/第六阶段验收与论文材料.md)。

商品图片使用千问 `Qwen-Image` 生成演示图，每件三张（正面、侧面、细节）。提示词和生成进度见 `output/imagegen/product-prompts.jsonl`、`catalog-manifest.json`，原图保存在同目录。侧面和细节图使用同件正面图作为参考；图片需通过人工检查后入库。商品接口的 `image_origins` 与 `images` 一一对应，来源记录供后台追溯；商品卡片只显示图片数量，详情提供图库切换，不展示来源文字。执行及断点续跑方法见 [商品图片生成](docs/商品管理接口.md#商品图片生成)。

本地图片状态（2026-10-13）：56 件未删除商品中，40 件已接入三图，共 120 张展示图片；另有 5 张待补齐配套视角的原图。剩余 16 件未完成图库。当前图片模型 `qwen-image-3.0-pro` 返回 `403 AccessDenied.Unpurchased`，需恢复模型调用权限后续跑；不合格图片已移至 `output/imagegen/rejected/`，不会进入商品图库。原始计划共 168 张，仍需补生成 43 张，全部原图及检查记录已保留。

淘宝对比数据边界：对比使用商家从淘宝页面核对后保存的记录，不会自动绕过淘宝登录或虚构销量。页面原文“月销”“已售”“人付款 / 人收货”分别保留，时间范围、件数及付款 / 收货人数分别分组，同口径内排序；接口格式校验不能代替商家对真实页面和商品相似性的核对。商品1“轻量防水旅行背包”已保存2条登录后人工核验的淘宝/天猫记录（迪卡侬20L、骆驼轻量背负款），证据见 `docs/evidence/taobao-20261012.json`；其余商品仍需逐项核验，缺少记录时界面显示缺数据。平台订单比较仅保留为 `source=platform` 接口选项，不作为淘宝数据。

导购和商品上新 Agent 支持通过 `.env` 接入千问 OpenAI 兼容接口；未填写 key 时使用可重复的本地兜底，测试和演示不依赖网络。商品上新价格和库存由人工填写，模型根据商品名、类目及可选资料生成三语文案；本地基础草稿不虚构具体性能或缺失翻译，发布前人工补全并审核。物流统一从“上海市浦东新区世纪大道1号”发出，高德地图以平滑曲线连接商家报告的节点和已送达终点，待送达地址仅显示标记，不计入已行经路线。详细地址解析失败时尝试同城市定位并标注近似；仍失败时明确提示未定位，不把终点替换为上海、不虚构中间节点。曲线为节点示意，真实承运商轨迹仍需接入物流服务商。

金额接口统一使用各币种的最小货币单位：CNY/USD 使用分，JPY 使用日元整数；商品和订单保留目标币种，商家汇总同时返回原币种明细和折算后的人民币分。测试使用临时 SQLite 数据库，不会清理或修改 `data/shop.db`。

本地演示账号：消费者 `demo@example.com / demo1234`；商家 `merchant@example.com / merchant1234`。注册接口只创建消费者账号，商家账号需要由平台侧配置。

## 界面与状态

前端直接运行原生 HTML、CSS 和 JavaScript，无需构建。首页包含居中搜索、真实商品横幅与分类/网格；订单页 `#orders` 展示购买快照图片、金额、原订单目的地、状态及售后操作。固定星云光幕不接收点击。宽屏用市场按钮、700px 及以下用原生目的地下拉框，两者不会同时进入键盘顺序；选市场同时更新语言、定价与 `body[data-market]`。12 个页面、组件与数据限制见 [OJO 界面映射](docs/OJO界面映射.md)。

`body[data-view]` 反映当前视图，工作台降低光幕亮度并让其静止。导购/售后抽屉通过 `body[data-agent-state]` 区分关闭、打开和等待回复；请求完成、失败或切换上下文后退出等待视觉。关闭抽屉后其控件不进入键盘顺序，按 `Esc` 返回入口。聊天只显示回复、商品、报价与时间，轨迹仍保留在商家端。标签页进入后台时暂停装饰动画；系统减少动态效果时，光幕、抽屉和图表使用静态呈现，轮播与账号素材仍可按原有规则操作。

复用 `frontend/vendor/` 的本地 Embla 和 ECharts。商品数据图表保留类目表，图表悬停与表格悬停/键盘焦点相互联动；高亮用边框和位置标记补充色彩。环图中心显示当前指标总量。

## 外部服务配置

复制 `.env.example` 为 `.env`，只在服务端填写真实密钥：

```bash
# macOS / Linux
cp .env.example .env
```

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

- `QWEN_API_KEY` 或 `DASHSCOPE_API_KEY`：千问文本 API Key。默认模型 `qwen-plus` 用于组单、语义导购和商品详情生成。普通选品使用[百炼 JSON Object](https://www.alibabacloud.com/help/en/model-studio/qwen-structured-output)、`temperature=0` 和非思考模式；仅明确拒绝结构化参数时，在原超时预算内降级请求一次，服务端仍执行同一校验。组单使用[百炼工具调用协议](https://www.alibabacloud.com/help/en/model-studio/qwen-function-calling)，每次最多 6 个模型轮次、总限时 18 秒，单轮受 `LLM_TIMEOUT` 限制。Qwen-Image 生图需要同地域的 `QWEN_IMAGE_BASE_URL`（业务空间端点）和 `QWEN_IMAGE_MODEL`。
- `AMAP_WEB_KEY`：高德 Web 服务 API Key，用于后端地址解析。
- `AMAP_JS_KEY`：高德 Web 端（JS API）Key，用于浏览器地图。
- `AMAP_SECURITY_CODE`：高德 JS API 安全密钥（若控制台要求）。
- `SHIP_FROM_ADDRESS`：统一发货地址，默认值为 `上海市浦东新区世纪大道1号`。
- `LANGFUSE_TRACING_ENABLED`、`LANGFUSE_BASE_URL`、`LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`：启用 Langfuse 并指定实例与项目；默认关闭。`LANGFUSE_CAPTURE_CONTENT=false` 时不上传提示词、聊天正文、商品文案及反馈评论。已有电商服务无需等待 Langfuse 启动即可运行。

本地 Langfuse 使用独立 Docker Compose，首次初始化后启动：

```bash
# macOS / Linux
.venv/bin/python scripts/setup_langfuse.py
docker compose --env-file .env.langfuse -f compose.langfuse.yml up -d
```

```powershell
# Windows PowerShell
.venv\Scripts\python.exe scripts\setup_langfuse.py
docker compose --env-file .env.langfuse -f compose.langfuse.yml up -d
```

访问 `http://localhost:3000`，登录邮箱和随机密码保存在未提交的 `.env.langfuse`；脚本仅追加 `.env` 中缺少的字段，不覆盖已配置值。使用 Cloud 时直接填写对应区域地址和项目密钥。在线评判配置见 [Langfuse 追踪与监控](docs/Langfuse追踪与监控.md#在线-llm-评判)。

密钥不会写入代码、电商数据库或电商接口响应；在线评判器配置会将千问密钥保存到 Langfuse 的加密模型连接中。高德地图申请入口：[高德开放平台](https://lbs.amap.com/)，Web 服务地理编码接口见[官方文档](https://lbs.amap.com/api/webservice/guide/api/georegeo)。千问兼容接口使用[阿里云百炼官方文档](https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope)中的 `https://dashscope.aliyuncs.com/compatible-mode/v1`。

## 测试

```bash
python3 tests/test_api.py
python3 tests/test_launcher.py
python3 tests/test_imagegen.py
python3 tests/test_observability.py
node --check frontend/app.js
node --check frontend/catalog.js
node --check frontend/workbench.js
node --check frontend/carousel.js
node --check frontend/auth-art.js
node --check frontend/i18n.js
node --check frontend/media.js
node --check frontend/details.js
python3 -m py_compile backend/*.py frontend/serve.py scripts/benchmark.py
python3 scripts/benchmark.py
```

真实浏览器回归使用 Playwright 驱动独立 Chromium，临时数据库和随机端口隔离现有服务，并模拟外部服务，不调用真实模型或地图。安装有 Playwright 和 Chromium 的环境可执行 `node tests/test_browser.cjs`；Node 包不在默认路径时设置 `NODE_PATH`，使用本机 Chrome 时设置 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 为浏览器可执行文件的绝对路径。`PYTHON` 可指定已安装项目依赖的解释器。

`python3 tests/test_api.py -k bundle` 覆盖需求解析、运费路由、超预算重报、必选项、跨市场语言、无 Key、时限和澄清。组单回归仅替换模型响应，使用真实目录和购物车计价。浏览器回归验证桌面和手机报价、推荐及历史商品链接、三语加入按钮和单次加入数量。

`python3 tests/test_api.py -k open_budget -k fuzzy_model` 验证十种开放问法在空白和玻璃杯历史会话中都进入千问 HTTP 适配层，覆盖否定旧主题、CNY 分位边界、新旧预算历史、USD/JPY 单位、显式币种冲突和模糊选品超限拒绝。浏览器回归验证代表性问法、贴线上限追问、冲突提示与详情链接；真实千问调用结果见[验收材料](docs/第六阶段验收与论文材料.md#开放式预算导购)。

`python3 tests/test_api.py -k chat_experience` 验证完整目录计数、三语单价条件、正文和卡片同源、耳机在售/未发布、消息时间与历史。Chrome 回归另验键盘详情和加购、可售快捷问题、三语时间及真实请求失败的浏览器时间。截图及合成千问结果见[聊天验收](docs/第六阶段验收与论文材料.md#聊天体验)。

新增回归覆盖消费者/商家独立导购历史、跨账号读写拒绝、失效令牌、收藏去重与取消统计、下架收藏、已完成订单评价、商家单次回复、并发重复提交、种子迁移幂等、前端身份切换与迟到响应、跨标签页身份同步、评价 HTML 转义和移动页面布局。接口规则见 [账号隔离、收藏与评价接口](docs/账号隔离收藏与评价接口.md)。

接口测试覆盖健康检查、登录注册、会话失效、角色越权、区域目录与报价、库存扣减、持久化购物车、跨账号隔离、下架商品清理、部分结算、订单归属和状态机、退货审核退款及库存回补、导购持久化与账号隔离、商品图片、完整类目树、物流节点、导购/客服 Agent、个性化推荐、匿名冷启动、Agent 反馈、商品发布、收藏和订单评价回复。导购回归验证话题切换、完整目录与新增商品检索、中英日标题、预算追问、缺货、模型编号校验和澄清分支；客服回归验证两类会话不可混用、混合历史迁移、订单号及运单号精确匹配、错位编号、重复及他人运单、售后各状态和超期资格、聊天只读。浏览器回归覆盖独立登录注册路由刷新、2 秒轮播及拖动跟手、导购售后隔离与记忆、订单卡片客服、送达终点及曲线控制点，以及角色导航、收藏、下单、评价、账号切换与移动端布局。新增三语描述编辑/生成/审核/发布、实际响应 token 解析及权限、全页市场切换、文件选择与拖入、类目高亮联动、处理后详情回归。当前问题摘要、根因、方案和验证范围见 [问题9修复与验证](docs/问题9修复与验证.md)，上一轮见 [问题8](docs/问题8修复与验证.md)，测试结果和性能数据见验收材料。

## 目录

```text
backend/app.py       FastAPI API、鉴权、订单与 Agent 业务服务
backend/integrations.py  千问与高德的无依赖 API 适配和 `.env` 配置
backend/catalog.py   商品字段校验、状态流转和乐观版本控制
backend/seed.py      24 个主类目的增量演示商品与一次性迁移
backend/guide.py     按当前对话检索完整商品目录、解析追问和预算
backend/bundle.py    组单需求约束、只读工具循环、整组核验
backend/support.py   售后意图、本人订单/运单精确匹配、只读物流与售后回答
backend/observability.py  Langfuse 生命周期、Agent 上下文、追踪关联与反馈评分
backend/market.py    淘宝商品采集字段、来源和销量原文校验
output/imagegen/     商品提示词清单及图片生成进度
scripts/generate_product_images.py  千问三视角图片生成、断点续跑及检查后入库
docs/账号隔离收藏与评价接口.md  角色、导购隔离、收藏、评价与回复规则
docs/购物车与订单接口.md 购物车持久化、订单归属和接口约束
docs/第六阶段验收与论文材料.md 第六阶段验收、性能基准和答辩演示脚本
scripts/benchmark.py    可重复的 SQLite/FastAPI 性能基准脚本
compose.langfuse.yml    独立本地 Langfuse 服务和持久卷
scripts/setup_langfuse.py  生成本地 Langfuse 凭据并追加缺少的应用配置
scripts/setup_langfuse_monitoring.py  配置千问在线评判器及采样规则
scripts/verify_langfuse.py  临时数据库请求到真实 Langfuse 的追踪、反馈及评判联调
docs/Langfuse追踪与监控.md  前两个在线阶段的部署、字段、权限和验收
frontend/index.html  消费者端与商家端页面
frontend/styles.css  页面视觉与响应式样式
frontend/app.js      前端状态、接口调用和交互
frontend/catalog.js  商家商品目录表格、编辑和状态操作
frontend/workbench.js  工作台导航、商品数据图表及账号切换清理
frontend/carousel.js   五件商品图片滑动、两秒轮播及自动播放生命周期
frontend/auth-art.js   登录注册商品图带循环与暂停生命周期
frontend/i18n.js       中英日固定界面文案与增量渲染翻译
frontend/media.js      共用原生文件选择、拖入、预览与移除
frontend/details.js    评价、售后、Agent 详情与用量展示
frontend/vendor/      本地 ECharts 5.6.0、Lucide 0.468.0、Embla 8.6.0 与许可证
frontend/serve.py    5166 端口静态文件服务
一键启动前后端.command  macOS 双击入口
start.command        macOS/Linux 前后端启动与进程清理
一键启动前后端.bat    Windows 双击入口
start.bat            Windows 命令行/双击启动包装脚本
start.ps1            Windows PowerShell 前后端启动与进程清理
.gitattributes       跨平台脚本行尾规范（.command LF / .bat & .ps1 CRLF）
tests/test_api.py    标准库 unittest 接口测试
tests/test_launcher.py  一键启动脚本测试
tests/test_observability.py  真实 Langfuse SDK 的 OTLP、评分、隐私及降级回归
tests/test_browser.cjs  临时服务与数据库上的真实浏览器端到端回归
```
