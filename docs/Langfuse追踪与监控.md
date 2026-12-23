# Langfuse 追踪与监控

当前范围对应流程图前两个在线阶段：追踪（Traces）和监控（Monitor）。第三至第五阶段的数据集、离线实验和离线评估不在本次实现范围。在线 LLM 评判属于第二阶段，由 Langfuse 自己异步执行。

## 架构与复用

```mermaid
flowchart LR
    UI[消费者导购 / 售后 / 商家上架] --> API[FastAPI Agent 服务]
    API --> SQL[(SQLite 业务记录)]
    API --> SDK[Langfuse Python SDK]
    SDK --> LF[Langfuse Web 接收 OTLP / Score]
    LF --> S3[(MinIO)]
    LF --> R[(Redis)]
    R --> W[Langfuse Worker]
    W --> CH[(ClickHouse)]
    LF --> PG[(PostgreSQL)]
    W --> Q[千问在线评判]
    CH --> DASH[追踪 / 会话 / 仪表盘 / 评分]
```

复用官方 `langfuse-python` SDK 和 Langfuse Docker Compose 拓扑。应用不引入 LangChain、LangGraph，也不改变现有模型和业务编排。SDK 固定为 `4.18.0`（支持 Python 3.10+）；本地服务固定为 `4.78.0`，不是浮动的 `latest`。SDK 采用 MIT 许可，服务核心采用 MIT、`ee` 目录另有许可；Compose 参考文件的许可保存在 `infra/langfuse/LICENSE`。此处只使用核心观测和公开 API；具体实例版本或授权限制以接口实际响应为准。

## 启动

先安装 `requirements.txt`。已有 `.venv` 且使用 uv 时可执行：

```bash
# macOS / Linux
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python scripts/setup_langfuse.py
docker compose --env-file .env.langfuse -f compose.langfuse.yml up -d
docker compose --env-file .env.langfuse -f compose.langfuse.yml ps
```

```powershell
# Windows PowerShell
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
.venv\Scripts\python.exe scripts\setup_langfuse.py
docker compose --env-file .env.langfuse -f compose.langfuse.yml up -d
docker compose --env-file .env.langfuse -f compose.langfuse.yml ps
```

Docker Desktop 必须运行。Web 绑定 `127.0.0.1:3000`，MinIO 绑定 `127.0.0.1:9090`；数据库、队列、Worker 均只在 Compose 内网，不发布宿主端口。项目名为 `atlascart-langfuse`，独立命名卷保存数据，不使用电商的 `data/shop.db`。

首次启动自动创建 AtlasCart 组织、`atlascart-agents` 项目及管理员。访问 `http://localhost:3000`，登录信息读取本机 `.env.langfuse` 的 `LANGFUSE_INIT_USER_EMAIL` 和 `LANGFUSE_INIT_USER_PASSWORD`。此文件含随机密钥、权限为 0600、已加入 Git 忽略。不要重新生成已部署实例的加密密钥。

初始化脚本保留已有配置，只为应用 `.env` 追加缺失的 Langfuse 字段。若已有模板中的 `false` 或空字段，需要填写项目密钥并把 `LANGFUSE_TRACING_ENABLED` 改为 `true`。重启电商后端后配置生效：

```bash
# macOS / Linux
./start.command
```

```powershell
# Windows PowerShell
.\start.bat
```

停止观测服务且保留数据：

```bash
docker compose --env-file .env.langfuse -f compose.langfuse.yml down
```

使用 Langfuse Cloud 时无需 Compose，将 `.env` 的实例地址、项目公钥及私钥改为目标项目配置，不能混用不同区域的密钥。

## 追踪

| 观察名 | 类型 | 内容 |
|---|---|---|
| `shopping_guide` | agent | 导购单轮根观察、策略、结果商品 ID、处理步骤 |
| `customer_service` | agent | 售后单轮根观察、职责边界或本人订单查询 |
| `product_listing` | agent | 上架草稿生成，保留人工审核边界 |
| `catalog.retrieve` | retriever | 真实目录规模、命中商品 ID、检索来源 |
| `search_products` / `quote_bundle` | tool | 组单实际检索与计价的耗时、工具校验或整组报价核验结果 |
| `support.lookup` | tool | 本人订单及售后只读查询的实际耗时 |
| `qwen.chat` | generation | 模型、请求参数、实际 token、调用失败；普通导购只发送本轮问句与已筛选候选 |
| `qwen.bundle` | generation | 组单模型每轮实际 token 和请求状态 |

每轮独立 trace；登录用户使用服务端验证的用户 ID 及 `conversation_id` 关联用户和会话，导购与售后使用不同会话。匿名导购不虚构持久会话，不从账号对象添加邮箱、地址，不记录认证 token 或 API 密钥。开启正文后用户自己在本轮消息中填写的个人信息也会随消息上传。上架不是聊天，不虚构会话 ID。

提示词来自现有业务代码，版本标签为 `shopping-catalog-bundle-v1`、`support-rules-v1`、`listing-copy-v1`，应用版本为 `BUILD_ID`。组单观察只记录工具状态、核验结果及用量，正文和模型原文不会导出。其他分支在正文采集开启时可检查实际模型请求、模型原始输出和应用最终答复。修改提示词时同步修改对应版本标签。

新运行保存 `langfuse_trace_id`、`latency_ms`、`strategy` 到 SQLite。旧表启动时增加可空列，旧记录不补造追踪和耗时。`latency_ms` 从进入 Agent 处理（权限和会话读取后）计至写入运行记录前，Langfuse 根观察同时覆盖会话消息保存及结果更新。

未启用观测或缺少凭据时继续本地处理。SDK 批量后台上传，实例断连不阻塞正常 Agent 响应；SDK 日志报告上传异常，进程退出时关闭 SDK 并刷出待发送数据。没有额外实现持久重试队列，长期断连可能丢失远端观测，SQLite 运行及反馈记录仍保留。

## 仪表盘和反馈

商家工作台 `#merchant/agents` 展示运行列表、耗时、真实 token 和监控汇总。`GET /api/v1/merchant/analytics/agents` 保留既有指标并新增：

| 字段 | 定义 |
|---|---|
| `monitoring.timed_runs` | 有耗时记录的运行数 |
| `monitoring.avg_latency_ms` / `p95_latency_ms` | 全部有耗时运行的平均值 / 最近秩 P95，毫秒；空集为 null |
| `monitoring.model_calls` | usage 中有模型名的调用次数 |
| `monitoring.model_failures` | usage.source 为 unavailable 的模型失败次数 |
| `monitoring.fallback_count` | strategy 为 local_fallback 的次数，含生成结果未被采用的运行 |
| `monitoring.reported_total_tokens` | 所有已知实际 token 的合计，未知项不当成 0；全部未知或无运行时为 null |
| `monitoring.unknown_usage_runs` | 用量缺失或 total_tokens 未报告的运行数 |
| `langfuse.state` | disabled / unconfigured / configured；configured 仅指配置完成，不表示远端已收到 |
| `langfuse.capture_content` | 当前正文采集开关 |

纯规则和未实际调用模型的兜底为 0 token。组单将各模型轮次已报告的用量汇总；任一轮未报告的字段为未知，后续请求失败时可保留此前成功轮次的用量，运行状态仍为 `unavailable`。工作台的模型用量按运行汇总，各次请求在 Langfuse 生成节点分别可查。Langfuse 费用面板需配置对应模型价格。`confidence` 表示系统自报置信度。

消费者给本人运行提交的反馈在 SQLite 提交成功后同步为 `user_rating`（NUMERIC，1–5）和 `user_helpful`（BOOLEAN，0/1），通过保存的 trace ID 关联原追踪。评分 ID 由运行编号与评分名称确定；无远端 trace 的历史记录不创建悬空分数。原来的本人归属、重复反馈 409、商家不能反馈等校验保持有效。

平台 API 列表不返回其他账号正文、用户 ID、会话 ID 或 trace ID；详情仅向运行所属商家返回自己的正文及 trace ID。Langfuse 管理员属于独立平台运营权限，项目密钥不下发前端。不要向普通商家分配可查看全平台对话的 Langfuse 项目权限。

在 Langfuse 的 Tracing/Observations 查看根观察和 generation，在 Sessions 查看多轮；Dashboard 按 environment、Agent 名、模型、版本筛选运行量、延迟、token 与等级，Scores 查看反馈和自动评判。监控本地失败、WARNING 兜底时同时检查 generation 的 ERROR，避免把正常规则路径算作模型故障。

## 在线 LLM 评判

`scripts/setup_langfuse_monitoring.py` 通过官方公开 API 配置 OpenAI 兼容的千问连接、`atlascart_response_quality` 评判器和 `AtlasCart online response quality` 在线规则。复用现有服务端千问密钥；启用后评判从 Langfuse Worker 调用模型，不在用户请求中追加一次同步模型调用。

```bash
# 创建连接和评判器，规则保持停用；重复执行复用同名对象。
.venv/bin/python scripts/setup_langfuse_monitoring.py
```

采集默认关闭正文。要运行内容质量评判，将应用 `.env` 的 `LANGFUSE_CAPTURE_CONTENT` 设为 `true`，重启后端，然后启用采样规则：

```bash
.venv/bin/python scripts/setup_langfuse_monitoring.py --enable --sampling 0.1
```

规则仅匹配当前 environment、`metadata.content_captured=true` 的三种 Agent 根观察；默认采样 10%，可按需要调整。输入映射为根观察 input、输出映射为根观察 output，避免只评判模型选品 JSON 却漏掉后端实际给用户的答复。质量分为 0–1，结合相关性、澄清、语言、验证商品和职责边界给出理由；不把未提供的真实订单状态当成已知事实。它不是事实正确性的独立证明。

正文关闭时脚本拒绝启用评判，防止对空内容打分。要停用规则，执行不带 `--enable` 的配置命令；正文开关同时控制 prompts、模型输出、最终答复及反馈评论。已上传内容不会因关闭开关自动删除。

评判器 API 不可用、模型凭据无效或无调用权限时直接报告失败；不会自动生成“通过”分数。脚本配置成功不等于模型已执行，验收需在 Langfuse 中看到实际评分及执行日志。

## 验证

```bash
.venv/bin/python tests/test_observability.py
.venv/bin/python tests/test_api.py
.venv/bin/python tests/test_launcher.py
```

观测测试使用真实 SDK、真实 OTLP protobuf 和本地 HTTP 接收器，验证父子链路、用户/会话关联、三类 Agent、真实 token、模型失败、反馈去重、正文开关及未配置降级；不调用真实模型，不上传开发者数据。接口与浏览器测试显式关闭观测，临时数据库不修改演示数据。

本地接收测试只能证明 SDK 发出了正确数据。服务联调还要确认 Web 健康、追踪可检索、Worker 处理成功，以及在线评判生成实际分数，不能将 configured 状态或一次 HTTP 接收当作完整验收。

真实联调脚本使用临时业务数据库，发送两轮导购、一次售后、一次上架和一次反馈；会使用已配置的千问服务，Langfuse 中保留验证追踪。独立的 `verification` 环境不混入日常运行。需验证在线评判时：

```bash
LANGFUSE_TRACING_ENVIRONMENT=verification LANGFUSE_CAPTURE_CONTENT=true \
  .venv/bin/python scripts/setup_langfuse_monitoring.py --enable --sampling 1
LANGFUSE_TRACING_ENVIRONMENT=verification LANGFUSE_CAPTURE_CONTENT=true \
  .venv/bin/python scripts/verify_langfuse.py --judge
# 联调完成后恢复日常环境和停用规则；不修改应用正文开关。
.venv/bin/python scripts/setup_langfuse_monitoring.py
```

2026-11-11 验收：本地 Langfuse 4.78.0 健康；4 条追踪、9 个观察节点可检索；`user_rating`、`user_helpful` 反馈已入库，在线千问评判返回 `source=EVAL` 的真实评分。记录见 [langfuse-current.json](evidence/langfuse-current.json)。分数仅验证执行和关联成功，不代表完整质量基准。56 项接口、4 项观测、3 项启动和 1 项图片测试通过，桌面/移动端浏览器回归通过，截图保存在 `output/langfuse-browser/`。本机日常电商观测已启用，正文采集关闭，在线评判规则停用，采样配置为 10%。
