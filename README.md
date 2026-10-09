# AtlasCart：应用 Agent 的跨境电商平台

这是毕业设计《应用 Agent 的跨境电商平台设计与实现》的本地演示实现。当前版本已完成最终版完善计划的第一至第六阶段，包含登录注册鉴权、商品目录管理、持久化购物车与订单用户关联、售后退款、个性化行为推荐、导购 Agent、客服 Agent、Agent 反馈、商家评估指标、并发测试和性能基准。

## 运行环境

- Python 3.9+
- 已安装 `fastapi`、`uvicorn`、`pydantic`
- Node.js 仅用于前端语法检查，不需要构建依赖

## 启动

macOS 可直接双击仓库中的 `start.command`，也可以在终端执行：

```bash
./start.command
```

脚本固定使用前端 5166 和后端 8188，先验证端口上的服务是否为 AtlasCart：如果是当前版本的本项目服务就复用，检测到旧版本时尝试重启已识别的项目进程，不会误报端口冲突；如果是其他服务才会停止启动并提示。服务就绪后会自动打开带版本参数的默认浏览器地址，确保前端 HTML、JavaScript 和 CSS 使用当前文件，不被旧缓存覆盖。按 Ctrl+C 会停止本次启动的服务；任一服务意外退出时也会清理本次启动的另一服务。日志保存在 `.logs/backend.log` 和 `.logs/frontend.log`。

自动化测试或不希望打开浏览器时可使用 `ATLAS_SKIP_BROWSER=1 ./start.command`。

脚本优先使用仓库的 `.venv/bin/python`（存在时），否则使用 `python3`。可通过 `PYTHON=/绝对路径/python ./start.command` 指定解释器。

手动分别启动两个服务：

```bash
python3 -m uvicorn backend.app:app --host 0.0.0.0 --port 8188
python3 frontend/serve.py
```

访问 <http://localhost:5166>；后端健康检查为 <http://localhost:8188/api/v1/health>。

首次启动会在 `data/shop.db` 创建 SQLite 数据库和演示商品。数据库只用于本地演示，不包含真实支付、物流或个人信息。

## 已实现功能

- 消费者端：商品检索、分类筛选、评分/价格排序、中文/英文/日文商品标题、目的地切换、区域价格、运费和税费预览。
- 账号鉴权：消费者注册/登录/退出、会话令牌、当前用户查询；消费者与商家角色隔离，订单和商家工作台接口均要求鉴权。
- 购物链路：加入购物车、到手价明细、模拟下单、订单列表、订单状态展示。
- 购物车与订单归属：登录消费者的购物车持久化到 SQLite，按用户隔离，刷新页面和重新登录可恢复；购物车支持数量增减、单行选择和全选，结算只提交已选商品，未选商品继续保留；下单成功在同一事务中清理已下单条目，订单按用户 ID 查询并保留商品快照。商品下架后读取购物车会清理失效明细并保留登录会话。
- 个性推荐：登录用户按本人浏览、加购、收藏和购买行为生成可解释推荐；匿名用户使用地区冷启动基线，并返回策略标识。
- Agent 评估：消费者可评价自己的导购/客服运行记录，商家工作台展示运行量、平均置信度、反馈评分、有帮助率和推荐行为转化指标。
- 客服与售后：订单物流查询、客服 Agent 订单问答、退货申请、商家审核、模拟退款和库存回补记录。
- 导购演示：根据自然语言提取简单购物意图，结合目的地和商品库存返回推荐，并展示处理轨迹。
- 商家端：销售/库存/订单看板、订单从已付款到运输中的状态流转、区域浏览与转化统计。
- 商品目录管理：商家可新增、编辑、删除（可恢复）、上架/下架商品，调整价格、库存、标签和英日标题；版本号与事务校验避免旧页面覆盖新库存，已删除或未上架商品不会进入消费者报价和下单。
- 上架管家：中文资料生成英日草稿，显示质量检查，人工审核后发布为正式商品。
- 响应式页面：桌面端网格、移动端单列布局、导购抽屉和结算弹窗。
- 第六阶段验收：覆盖交易边界、并发库存、重复审核、退款事务回滚、数据库迁移和浏览器流程；为事件、订单、售后、物流和 Agent 查询建立索引；基准数据和答辩脚本见 [第六阶段验收与论文材料](docs/第六阶段验收与论文材料.md)。

导购和商品上新 Agent 支持通过 `.env` 接入千问 OpenAI 兼容接口；未填写 key 时使用可重复的本地兜底，测试和演示不依赖网络。商品上新只由人工填写价格和库存，详情描述按类目生成并在发布前人工审核。物流统一从“上海市浦东新区世纪大道1号”发出，订单物流详情可加载高德地图轨迹；真实承运商轨迹仍需后续接入物流服务商。

金额接口统一使用各币种的最小货币单位：CNY/USD 使用分，JPY 使用日元整数；商品和订单保留目标币种，商家汇总同时返回原币种明细和折算后的人民币分。测试使用临时 SQLite 数据库，不会清理或修改 `data/shop.db`。

本地演示账号：消费者 `demo@example.com / demo1234`；商家 `merchant@example.com / merchant1234`。注册接口只创建消费者账号，商家账号需要由平台侧配置。

## 外部服务配置

复制 `.env.example` 为 `.env`，只在服务端填写真实密钥：

```bash
cp .env.example .env
```

- `QWEN_API_KEY` 或 `DASHSCOPE_API_KEY`：千问 API Key；默认模型为 `qwen-plus`，模糊导购问题和商品详情生成会调用它。
- `AMAP_WEB_KEY`：高德 Web 服务 API Key，用于后端地址解析。
- `AMAP_JS_KEY`：高德 Web 端（JS API）Key，用于浏览器地图。
- `AMAP_SECURITY_CODE`：高德 JS API 安全密钥（若控制台要求）。
- `SHIP_FROM_ADDRESS`：统一发货地址，默认值为 `上海市浦东新区世纪大道1号`。

密钥不会写入代码、数据库或接口响应。高德地图申请入口：[高德开放平台](https://lbs.amap.com/)，Web 服务地理编码接口见[官方文档](https://lbs.amap.com/api/webservice/guide/api/georegeo)。千问兼容接口使用[阿里云百炼官方文档](https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope)中的 `https://dashscope.aliyuncs.com/compatible-mode/v1`。

## 测试

```bash
python3 tests/test_api.py
python3 tests/test_launcher.py
node --check frontend/app.js
python3 -m py_compile backend/app.py frontend/serve.py
python3 scripts/benchmark.py
```

接口测试覆盖健康检查、登录注册、会话失效、角色越权、区域目录、区域报价、库存扣减、持久化购物车、跨账号隔离、下架商品清理、部分结算、订单用户归属、订单状态机、退货审核、模拟退款、库存回补、重复退款保护、导购/客服 Agent、个性化推荐、匿名冷启动、Agent 反馈与商家评估、物流时间线、退货申请和上架审核发布链路。浏览器级验证覆盖未登录拦截、消费者登录、商家登录、目的地/语言切换、个性推荐、导购对话、购物车刷新恢复、数量增减、单行选择、全选和空选择保护、购物车到手价、模拟结算、消费者提交退货、商家审核退款、订单物流与售后、订单看板、发货操作和商品发布。

## 目录

```text
backend/app.py       FastAPI API、鉴权、订单与 Agent 业务服务
backend/integrations.py  千问与高德的无依赖 API 适配和 `.env` 配置
backend/catalog.py   商品字段校验、状态流转和乐观版本控制
docs/购物车与订单接口.md 购物车持久化、订单归属和接口约束
docs/第六阶段验收与论文材料.md 第六阶段验收、性能基准和答辩演示脚本
scripts/benchmark.py    可重复的 SQLite/FastAPI 性能基准脚本
frontend/index.html  消费者端与商家端页面
frontend/styles.css  页面视觉与响应式样式
frontend/app.js      前端状态、接口调用和交互
frontend/catalog.js  商家商品目录表格、编辑和状态操作
frontend/serve.py    5166 端口静态文件服务
start.command        一键启动与进程清理（macOS 可双击）
tests/test_api.py    标准库 unittest 接口测试
tests/test_launcher.py  一键启动脚本测试
```
