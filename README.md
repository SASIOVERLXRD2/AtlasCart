# AtlasCart：应用 Agent 的跨境电商平台

这是毕业设计《应用 Agent 的跨境电商平台设计与实现》的最终版演示实现。当前版本完成前三阶段基础链路，并补齐行为推荐、导购 Agent、客服 Agent、物流时间线、售后申请和 Agent 运行记录，适合本地答辩演示。

## 运行环境

- Python 3.9+
- 已安装 `fastapi`、`uvicorn`、`pydantic`
- Node.js 仅用于前端语法检查，不需要构建依赖

## 启动

macOS 可直接双击仓库中的 `start.command`，也可以在终端执行：

```bash
./start.command
```

脚本固定使用前端 5166 和后端 8188，先验证端口上的服务是否为 AtlasCart：如果已经是本项目服务就直接复用，不会误报端口冲突；如果是其他服务才会停止启动并提示。服务就绪后会自动打开默认浏览器访问 `http://localhost:5166`。按 Ctrl+C 会停止本次启动的服务；任一服务意外退出时也会清理本次启动的另一服务。日志保存在 `.logs/backend.log` 和 `.logs/frontend.log`。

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
- 购物链路：加入购物车、到手价明细、模拟下单、订单列表、订单状态展示。
- 个性推荐：记录加购/购买行为，按地区、库存、评分和行为信号生成可解释推荐。
- 客服与售后：订单物流查询、客服 Agent 订单问答、退货申请和商家售后列表。
- 导购演示：根据自然语言提取简单购物意图，结合目的地和商品库存返回推荐，并展示处理轨迹。
- 商家端：销售/库存/订单看板、订单从已付款到运输中的状态流转、区域浏览与转化统计。
- 上架管家：中文资料生成英日草稿，显示质量检查，人工审核后发布为正式商品。
- 响应式页面：桌面端网格、移动端单列布局、导购抽屉和结算弹窗。

导购、客服、翻译和推荐使用可重复的本地演示逻辑，模块边界已为真实 LLM、向量检索和推荐模型预留替换点；真实支付、物流和清关平台不在本地演示范围内。

金额接口统一使用各币种的最小货币单位：CNY/USD 使用分，JPY 使用日元整数；商品和订单保留目标币种，商家汇总同时返回原币种明细和折算后的人民币分。测试使用临时 SQLite 数据库，不会清理或修改 `data/shop.db`。

## 测试

```bash
python3 tests/test_api.py
python3 tests/test_launcher.py
node --check frontend/app.js
python3 -m py_compile backend/app.py frontend/serve.py
```

接口测试覆盖健康检查、区域目录、区域报价、库存扣减、订单状态机、导购/客服 Agent、推荐、物流时间线、退货申请和上架审核发布链路。浏览器级验证覆盖目的地/语言切换、个性推荐、导购对话、购物车到手价、模拟结算、订单物流与售后、订单看板、发货操作和商品发布。

## 目录

```text
backend/app.py       FastAPI API、SQLite 数据模型和业务服务
frontend/index.html  消费者端与商家端页面
frontend/styles.css  页面视觉与响应式样式
frontend/app.js      前端状态、接口调用和交互
frontend/serve.py    5166 端口静态文件服务
start.command        一键启动与进程清理（macOS 可双击）
tests/test_api.py    标准库 unittest 接口测试
tests/test_launcher.py  一键启动脚本测试
```
