# Text2SQL

Python + FastAPI 自然语言查数应用。支持数据库 Schema、独立指标口径、多轮澄清、结构化查询意图、OpenAI 兼容模型生成 SQL、AST 安全校验、SQL 语义验证与一次有界修复、结果正确性评测、查询证据链、ECharts 图表、证据型经营建议和查询历史。当前模型访问已统一到 LangChain Model Gateway，查询执行经过 Tool Runtime，上下文经分层裁剪后进入模型；详细设计见 [Agent Harness 架构](docs/ARCHITECTURE.md)，逐项对照上下文工程指南的重构审计见 [Refactor Audit](docs/REFACTOR_AUDIT.md)。

## 目录结构

```text
app/
├── api/             # FastAPI 应用、中间件和路由
├── domain/          # 业务模型、SQL 安全、语义校验、Prompt、Schema 检索
├── infrastructure/  # MySQL、查询执行、历史、会话、保存视图、Excel
├── workflows/       # Text2SQL（契约/上下文/Planner/筛选）和经营建议
├── tools/           # 应用自有只读 SQL 工具
├── harness/         # 通用 Context、Model Gateway、Tool Runtime、Trace
├── evaluation/      # 临时 fixture、比较、执行和报告
└── static/          # 单页前端
```

代码统一使用 `app/api`、`app/domain`、`app/infrastructure`、`app/workflows` 和 `app/harness` 下的正式模块路径；不保留旧路径兼容 alias。更完整的边界说明见 [Agent Harness 架构](docs/ARCHITECTURE.md)。

## Agent Harness 架构

主链路采用确定性编排，不做自由 ReAct 循环：模型只生成结构化 `QueryPlan`，后端负责安全、语义、执行和证据验证。

```text
HTTP / trace middleware
  → Workflow 状态机
  → ContextBuilder（信任级别、优先级、Token 预算）
  → LangChain ModelGateway（ChatOpenAI、超时、重试、usage、错误分类）
  → SQL AST / 语义校验
  → ToolRuntime（allowlist、Pydantic 参数、只读 SQL 工具）
  → 只读数据库
  → 结果校验 / 证据链 / 可选经营建议
```

- `app/harness/model_gateway/gateway.py`：所有模型调用通过 LangChain，不再由业务模块直接请求 Chat Completions。
- `app/harness/context/builder.py`：只有系统策略进入 system message；Schema、目录、历史、结果都带来源和信任标记，超预算时先丢低优先级来源，再把更旧的会话压缩成确定性摘要。
- `app/domain/schema_retrieval.py`：数据库表数量超过预算时，按当前问题、指标目录、表字段和外键关系选择相关 Schema；小库仍保持全量 Schema 行为。
- `app/harness/tool_runtime/runtime.py`：模型不能提供数据库引擎或选择未注册工具；SQL 执行入口会再次做 AST 只读校验，并记录 validating/scheduled/executing/success/error 状态。
- `app/harness/workflow/state_machine.py`：显式状态迁移，终态后不可继续执行。
- `app/harness/observability/tracer.py`：记录 request/run/model/tool 事件，默认只保存元数据和内容哈希，不保存完整 Prompt 或结果行。
- 模型输出默认请求 JSON mode，同时保留 Pydantic 和业务校验；不支持 `response_format` 的服务可通过 `LLM_JSON_MODE=false` 关闭。

当前仍是单 Agent + 确定性 Text2SQL 工作流。没有为了“多 Agent”而引入自由协作循环：该业务路径稳定、可测试，多 Agent 只会增加上下文隔离和 Token 成本。

每个响应都带 `X-Trace-Id`，可用 `GET /api/v1/traces/{trace_id}` 查看最近请求的内存 Trace。当前 Trace 为进程内有界存储，尚未接入 OpenTelemetry 或持久化任务队列。

## 快速开始

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
```

在 `.env` 中配置 MySQL 业务库、查询历史库、会话库连接串，以及 `LLM_API_KEY` 和 `LLM_MODEL`。MySQL 初始化、权限和运维见 [MySQL 运行与运维](docs/MYSQL_OPERATIONS.md)，然后启动：

```bash
uvicorn app.api.main:app --reload
```

打开 `http://127.0.0.1:8000/docs` 查看接口文档。打开 `http://127.0.0.1:8000/` 使用单页查询界面，支持自然语言提问、澄清追问、结果摘要、SQL 和数据表格、ECharts 图表、查询历史。一个问题可包含最多 4 项不同指标/维度分析，每项分别展示 SQL、证据、图表和结果；某项失败时其他成功结果仍会显示。图表加载完成后可点击“下载 PNG”保存 2 倍分辨率图片。结果区的“保存为标签”可将已校验的查询加入页面常用视图；筛选描述可以留空，留空会保存原查询的全部结果（按页展示），并支持全文搜索、默认字段筛选和排序；填写描述时需先预览确认筛选项。点击标签后会用保存的只读 SQL 查询最新数据，不重新生成 SQL 或识别查询意图；只有原查询明确要求经营建议时，首次打开或筛选结果变化后才基于最新结果重生成建议。没有建议意图时只按保存的 SQL 和 DSL 查询。翻页和导出 Excel 时会保留当前建议，不重复调用模型。常用视图支持全文搜索、字段筛选、排序和服务端分页，筛选范围是该查询实际输出的字段。标签存于 `data/saved_views.json`，当前无登录设计下为项目实例共享。需要指定图表时，在问题中加“用折线图/柱状图/饼图展示”，例如“按日期统计每天销售额，用折线图展示”。写“只看表格”或“不要图表”可隐藏图表。ECharts 6.0.0 从 jsDelivr 按需加载，因此浏览器需要可访问该 CDN；加载失败时表格仍可用。

## API

- `GET /health`：健康检查。
- `GET /api/v1/schema`：读取表、字段和外键关系；Schema 缓存最多 5 分钟，过期后下次读取时自动刷新。
- `POST /api/v1/schema/refresh`：立即重新扫描数据库结构并更新当前进程缓存。
- `GET /api/v1/catalog`：读取业务指标与固定查询模板。
- `POST /api/v1/query`：自然语言生成并执行只读 SQL，返回结构化 `query_spec` 证据、逐项 `semantic_checks`、SQL、数据行、摘要和可选图表；明确请求营销/经营建议时，`evidence` 会附带建议引用的实际结果字段和值；不完整问题会返回澄清问题。
- `GET /api/v1/saved-views`：列出无登录共享的常用查询标签。
- `POST /api/v1/saved-views`：二次执行并校验查询，保存为常用标签。
- `POST /api/v1/saved-views/{id}/run`：按参数执行保存视图，支持限定字段筛选、关键词搜索、白名单排序和分页；每次执行重新检查只读 SQL、筛选 DSL、结果字段，以及视图保存时记录的源表结构（旧视图没有签名时沿用原有检查），并读取当前数据库数据。只有保存时记录了建议意图，默认才根据最新筛选结果生成建议；客户端可传 `include_insights: true/false` 显式开启或跳过建议生成，页面翻页和导出时会跳过模型调用。
- `GET /api/v1/history?limit=20`：读取最近查询记录。
- `GET /api/v1/runtime`：读取不含密钥的运行时快照，包括模型角色路由、上下文预算、Prompt 版本、工具策略和 Trace 配置。
- `GET /api/v1/tools`：读取 allowlisted 工具定义、输入 JSON Schema、风险等级、版本、审批要求和产物外置阈值。
- `GET /api/v1/traces?limit=20`：列出最近 Trace 的聚合摘要，包括模型调用数、工具调用数、Token 总数和错误事件数。
- `GET /api/v1/traces/{trace_id}`：读取最近一次请求的元数据级 Trace；响应头 `X-Trace-Id` 可用于定位。

常用视图使用版本 2 的页面 DSL 描述整页组件树，组件包括标题、筛选区、表格、分页、建议面板和 Excel 导出按钮。页面节点用 `componentName` 指定固定组件，用 `props` 绑定视图数据、查询结果、筛选 DSL 或页面状态；`actions` 只能触发已登记的视图查询和导出操作。浏览器通过固定组件注册表渲染这些节点，不执行 DSL 中的 JavaScript。这个运行时结构参考了 [Alibaba lowcode-engine 的组件树和 Renderer 设计](https://github.com/alibaba/lowcode-engine/blob/main/docs/docs/guide/expand/runtime/renderer.md)，当前提供运行时渲染，没有可视化搭建器。没有页面 DSL 的历史视图会在读取时临时包装成默认页面，不会自动改写 `data/saved_views.json`。

例如，表格节点可把数据绑定到查询结果：

```json
{
  "componentName": "Table",
  "props": {
    "columns": {"type": "Binding", "value": "result.columns"},
    "rows": {"type": "Binding", "value": "result.rows"}
  }
}
```

查询请求示例：

```json
{"question":"各城市的客户数量是多少？","max_rows":50,"session_id":"optional-existing-session-id"}
```

普通 Text2SQL 查询需要用户明确提出经营建议，例如“统计各城市已支付金额并给出营销建议”。也可以在同一个问题里要求多项分析，例如“统计总营收、按客户统计订单数、展示每日营收趋势，并按城市统计订单数，最后给出营销建议”；每项分析独立执行，建议汇总成功结果并标记证据来源。保存查询时会记录是否要求建议；只有记录了建议意图的常用视图，才会在首次打开或筛选条件变化后基于最新结果重新生成建议。没有建议意图时只按已保存 SQL 和 DSL 查数据；翻页和导出不重复调用模型。图表支持折线、柱状和饼图，多数值字段会作为多系列展示；行数较多时可在图中缩放查看。

## Schema 结构

应用启动时扫描数据库结构并缓存在进程内。`get_schema()` 在缓存过期后会于下一次调用时自动重扫，默认 TTL 为 5 分钟；`POST /api/v1/schema/refresh` 可立即刷新当前进程。`refresh_schema()` 执行实际扫描。响应中的 `tables` 是列表，每张表对应一个元素。以演示库为例：

```json
[
  {
    "name": "customers",
    "columns": [
      {"name": "id", "type": "INTEGER", "nullable": true, "primary_key": true},
      {"name": "name", "type": "TEXT", "nullable": false, "primary_key": false},
      {"name": "city", "type": "TEXT", "nullable": false, "primary_key": false}
    ],
    "relationships": []
  },
  {
    "name": "orders",
    "columns": [
      {"name": "id", "type": "INTEGER", "nullable": true, "primary_key": true},
      {"name": "customer_id", "type": "INTEGER", "nullable": false, "primary_key": false},
      {"name": "amount", "type": "REAL", "nullable": false, "primary_key": false}
    ],
    "relationships": [
      {
        "columns": ["customer_id"],
        "references_table": "customers",
        "references_columns": ["id"]
      }
    ]
  }
]
```

字段含义：

- `columns`：每列的名称、类型、是否允许为空、是否主键。模型生成 SQL 时只能从这里选列，不会编造字段。
- `relationships`：外键关系，即 `orders.customer_id → customers.id`。模型写多表查询时靠它确定 `JOIN ... ON` 条件；没有这条信息只能靠列名猜测，表名不规范时容易连错。

这份结构同时用于两处：拼进 Text2SQL 的提示词（告诉模型数据库里真实存在什么），以及 SQL 语义校验（核对生成的 SQL 引用的表和列是否真实存在）。

### Schema 如何放进模型提示词

查询时，`get_schema()` 先返回缓存的表结构。`app/workflows/text2sql/planner.py` 调用 `app/workflows/text2sql/context.py` 的 `_schema_prompt()` 再遍历每张表，把表名、字段、主键和外键关系拼成普通文本，最后通过 `Schema:` 一并发给模型。这个过程只是把结构整理成模型易读的文字，不会查询业务数据。

例如会整理成：

```text
Table orders: id (INTEGER PRIMARY KEY), customer_id (INTEGER)
  Foreign key: orders.customer_id -> customers.id
```

### 数据库表结构变更后怎么同步

业务数据库由它的归属服务负责维护结构和版本化迁移；本项目只读业务库，不在这里直接改生产表。迁移成功后，各进程会在 Schema 缓存过期后的下一次读取时自动更新；需要立即生效时，可刷新各进程的缓存或滚动重启实例。

新保存的常用视图会记录 SQL 引用表的列名和数据库类型。Schema 刷新后，视图下次运行会比较该签名；引用表结构或字段类型变化时，接口返回 422 并提示重新保存。现有 4 个历史视图已按当前 Schema 回填签名；之后新增的视图会在保存时自动记录。

如需立即刷新而不等待 5 分钟 TTL，可在迁移成功后调用刷新接口。单进程本地开发可执行：

```bash
python scripts/refresh_schema.py --url http://127.0.0.1:8000
```

多实例且每个实例只运行一个进程时，给每个实例的直连地址各传一次 `--url`；脚本会逐个刷新，并在任何一个失败时返回非零退出码，适合接入迁移流水线：

```bash
python scripts/refresh_schema.py \
  --url http://text2sql-1.internal:8000 \
  --url http://text2sql-2.internal:8000
```

不要用负载均衡器的同一个地址代替所有实例地址：一次请求只会到达一个进程，而 Schema 缓存是进程内的。若一个实例运行多个 worker，刷新请求也只能命中其中一个 worker；其他 worker 会在各自缓存 TTL 到期后更新，或通过滚动重启立即更新。MySQL 业务表由业务系统维护，本项目只读查询，不在应用内创建或写入业务表。

## 配置

复制 `.env.example` 为 `.env` 后按需设置：

- `DATABASE_URL`：MySQL 业务只读库，例如 `mysql+pymysql://user:pass@host:3306/text2sql?charset=utf8mb4`；运行时配置只接受 MySQL。
- `QUERY_HISTORY_URL`：MySQL 查询历史库，例如 `mysql+pymysql://user:pass@host:3306/text2sql_state?charset=utf8mb4`。
- `LLM_PROVIDER`、`LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`：模型供应商与 OpenAI-compatible 配置。当前工厂支持 `openai`、`openrouter`、`deepseek`、`qwen`、`ollama`、`lmstudio`；本地 Ollama/LM Studio 可不需要 API Key。
- `LLM_PLANNER_MODEL`、`LLM_INSIGHT_MODEL`：按角色路由模型；留空时使用 `LLM_MODEL`。
- `LLM_TIMEOUT_SECONDS`、`LLM_MAX_RETRIES`、`LLM_MAX_OUTPUT_TOKENS`、`LLM_MAX_CONCURRENCY`：模型调用超时、有界重试、输出上限和全局并发上限。
- `LLM_JSON_MODE`：是否向兼容模型请求 `response_format={"type":"json_object"}`；不支持该参数时设为 `false`。
- `LLM_STRUCTURED_OUTPUT`：是否对计划、筛选和经营建议使用 LangChain `with_structured_output`；不支持 Tool Calling/JSON Schema 时设为 `false`，系统会回退到 JSON 文本解析。
- `SCHEMA_CONTEXT_MAX_TABLES`：进入模型上下文的最大 Schema 表数；超出后按问题和指标目录检索相关表。
- `CONTEXT_MAX_INPUT_TOKENS`、`CONTEXT_RESERVED_OUTPUT_TOKENS`：Context Builder 的输入预算与输出预留。
- `SESSION_CACHE_TTL_SECONDS`、`SESSION_CACHE_MAX_ENTRIES`：会话读取的进程内 TTL 缓存；MySQL 状态库仍是唯一真实数据源。
- `CONVERSATIONS_URL`：MySQL 会话库连接串，通常与查询历史共用 state schema。
- `TRACE_MAX_RUNS`、`TRACE_LOG_PATH`：进程内 Trace 保留数量，以及可选的 JSONL 持久化路径。
- `TOOL_POLICY_MODE`、`TOOL_ALLOWLIST`：`read_only|auto|deny_all` 工具策略和逗号分隔的 allowlist。
- `TOOL_OUTPUT_MAX_CHARS`、`ARTIFACT_DIR`：超过阈值的工具结果写入 Artifact 目录；`ARTIFACT_DIR` 留空时只记录结果大小，不落盘。
- `WECOM_BOT_ID`、`WECOM_BOT_SECRET`：企业微信智能机器人凭据；仅从运行环境读取。
- `WECOM_AIBOT_AUTOSTART`：显式设为 `true` 才连接企业微信，默认关闭。
- `WECOM_ALLOWED_USER_IDS`：允许使用机器人的企业微信 UserID，多个值用逗号分隔；未配置时拒绝所有消息，设为 `*` 时允许所有能向机器人发送消息的账号。
- `WECOM_BOT_WS_URL`：企业微信 AIBot WebSocket 地址，默认使用官方长连接地址。
- `QUERY_TIMEOUT_SECONDS`、`QUERY_MAX_ROWS`：查询超时和默认行数上限。
- `QUERY_REGISTRY_PATH`：高频查询模板 YAML 文件路径。
- `SEMANTIC_CATALOG_PATH`：唯一业务指标口径 YAML 文件路径。表、字段和外键关系只从实时数据库 Schema 读取；指标依赖的表由指标表达式得出。

MySQL 驱动 `pymysql` 已作为运行依赖安装，运行时连接串必须使用 MySQL。

启用企业微信机器人前，在运行环境中设置 BotID、Secret、`WECOM_AIBOT_AUTOSTART=true` 和 `WECOM_ALLOWED_USER_IDS`，然后重启 Text2SQL。若希望所有能向机器人发送消息的账号都能使用，将 `WECOM_ALLOWED_USER_IDS` 设为 `*`；这会对这些账号开放业务数据查询与分析。群聊真实 @ `tosql` 后，机器人先显示处理中状态，完成后在同一个回复气泡里替换成最终结果；`@rag` 前缀仍由长连接兼容处理。复制来的普通文本 `@tosql` 不会触发长连接回调；可选群消息轮询能处理这类文本，但默认关闭，只读取 `WECOM_GROUP_POLL_CHAT_IDS` 明确列出的群。轮询没有原始回调上下文，回复会作为普通新消息发送，不能更新真实 @ 回复气泡。

启用群消息轮询时，在运行环境中设置 `WECOM_GROUP_POLL_ENABLED=true`、`WECOM_GROUP_POLL_CHAT_IDS`（逗号分隔的群会话 ID）、`WECOM_CLI_CONFIG_DIR`（已绑定 tosql 的 wecom-cli 配置目录）和 `WECOM_CLI_COMMAND`（默认 `wecom-cli`），然后重启服务。群 ID 使用同一 CLI 配置查询群列表所得的 `chat_id`，查询参数按 CLI 的群列表 schema 提供。轮询间隔由 `WECOM_GROUP_POLL_INTERVAL_SECONDS` 控制，默认 10 秒；只处理以 `@tosql` 开头的文本，并沿用 `WECOM_ALLOWED_USER_IDS`。CLI 需有读取会话消息的权限。企微 CLI 只提供近 7 天消息且没有稳定消息 ID，程序用群、发送人、时间和正文指纹去重；重叠窗口或重复消息存在少量误合并风险。轮询不会记录消息正文到应用日志。

机器人只分析当前业务库里能查到的数据，不提供实时股票或证券行情；业务库仍只读。实际 `.env` 由部署者自行配置，本项目不会自动写入凭据。

高频问题可在 `query_registry.yaml` 中配置为固定 SQL 模板，通过 `match_phrases` 完整匹配问题后直接执行，避免带额外筛选条件的问题误用静态模板；其他问题走模型生成 SQL 的长尾路径。修改 YAML 后重启服务以重新加载目录。

模型计划需为每个分析项返回独立 SQL 和 `query_spec`，字段包含指标、维度、时间范围、显式筛选、排序和用户指定的行数；单个复合问题最多执行 4 项。SQL 执行前会用 SQLGlot 检查指标表达式、目录要求的指标过滤、维度分组、真实 Schema 中的外键关系、时间边界、排序和行数；每项分析的语义校验、数据库执行或结果字段校验失败时，各自最多修复一次，修复必须保留原始 `query_spec`。模板查询也使用目录内的结构化意图，并经过相同的语义校验。

`generate_plan()` 会把模型返回内容封装成 `QueryPlan` 对象，供后续代码统一处理。单条查询的结构示意：

```python
QueryPlan(
    action="execute",
    sql="SELECT ...",
    query_spec=BusinessQuerySpec(
        metrics=["paid_order_count"],
        dimensions=["customers.city"],
        time_range=None,
        filters=[],
        order_by=[],
        limit=None,
    ),
    queries=[
        PlannedQuery(
            question="按城市统计已支付订单数",
            sql="SELECT ...",
            query_spec=BusinessQuerySpec(...),
        )
    ],
)
```

`queries` 保存全部分析项；顶层的 `sql` 和 `query_spec` 指向第一项，方便旧的单查询逻辑读取。`QueryPlan` 只表示“准备执行”或“需要澄清”，本身不执行 SQL。

## 离线评测

```bash
# 黄金 SQL 与评测器回归，不调用模型
python scripts/evaluate.py --mode mock --report evals/reports/mock-current.json
# 安全专项，仅本地规则验证，不调用模型
python scripts/evaluate.py --mode mock --safety-only --report evals/reports/sql-safety-current.json
# 当前模型首轮输出评测，最多同时生成 4 题，调用已配置模型
python scripts/evaluate.py --mode live --concurrency 4 --report evals/reports/live-current.json
# 按题型或题目定位失败，避免重复跑全量
python scripts/evaluate.py --mode live --category compound --report evals/reports/compound-current.json
python scripts/evaluate.py --mode mock --case-id customer-id-membership
# Harness 行为回归：workflow 状态、tool 选择、调用次数和危险 SQL 是否被阻断
python scripts/evaluate_harness.py --report evals/reports/harness-behavior-current.json
```

固定题集有 200 道执行类问数题（172 单查询、28 复合），另有 8 道澄清／Schema 能力边界题；执行类对应 238 个黄金 SQL 分析项。SQL 安全集包含危险与合法 SELECT 各 200 条，另有 20 条策略／非法输入边界，总计 420 条。题集按现有 `customers` / `orders` 的实际字段和指标设计，包含过滤、关联、分组、时间范围与粒度、Top-N、多指标、空结果等场景；所有黄金结果均在隔离的临时评测数据库中校验，不连接或改写运行中的 MySQL `DATABASE_URL`。

报告分别统计执行成功、预期字段结果正确、查询意图匹配、SQL-spec 规则通过、综合通过、澄清、安全拦截与安全误拦，并按题型提供失败记录。复合题全部分析通过才算整题通过；澄清题有独立分母。模型生成或 SQL 执行失败保留在应执行题分母中。结果比较支持严格排序或显式无序多重集，数值容差不掩盖业务值差异；额外投影字段的偏差由意图指标单独记录。

`mock` 仅证明题集、黄金 SQL 和评分管线可回归，不能代表模型准确率；`live` 测量当前模型的首轮计划，不经过 API 的一次修复、会话历史、经营建议生成或常用视图流程。报告记录模型、时间、题集 SHA256、耗时和模式；当前模型接口没有向评测器返回 Token 用量，因此不估算成本。退出码 `0` 为全部检查通过、`1` 为已生成报告但存在评测失败、`2` 为配置／题集错误。

这些题是人工整理的固定演示题，数据仅有 3 位客户与 4 笔订单，不能作为 200 项真实业务需求、独立盲测或生产库准确率。SQL 安全用例由本地 AST 校验，与模型准确率无关；合法用例只覆盖当前支持的 SELECT 子集。详细格式、指标范围和报告见 [评测说明](evals/README.md)；本轮实测见 [2026-10-08 扩充评测报告](evals/reports/evaluation-expanded-20261008.md)。 通用生成／语义校验改进后的同题复测与失败归因见 [Text2SQL 质量与面试说明](evals/reports/text2sql-quality-interview-20261008.md)。SQL 覆盖与面试重点见 [200 条 SQL 安全回归说明](evals/reports/sql-safety-200-interview-20261008.md)。已有 `evals/reports/live.json` 保留旧版 16 题结果；新增报告使用独立文件名。

`evals/insight_intent_cases.jsonl` 固定测试经营建议意图识别，`tests/test_insights.py` 检查建议依据字段和值是否能在查询结果中找到，以及二次复核是否逐条处理建议中的主张和证据。

## 安全边界

执行前使用 SQLGlot 解析并拒绝非单条 `SELECT`、写入语句、锁定读取及 `SELECT INTO`，并强制行数上限。MySQL 执行层启用只读保护和查询超时；生产环境仍应使用只读数据库账号。高精度 Decimal 以字符串返回以避免精度损失。

普通 Text2SQL 查询只有在用户明确请求营销/经营建议时才会触发分析；常用视图只有保存时记录了建议意图，才会在首次打开或筛选结果变化后基于新结果再次生成建议。分析最多使用 25 行查询结果，发送给 `.env` 中配置的模型；建议必须引用结果中的字段和值。系统先用代码确认字段和值确实来自结果，再用一次额外的模型请求拆分事实主张并逐条复核；复核沿用同一个模型配置，不需要安装 Ragas。不支持的建议会被过滤，复核缺项或调用失败时则隐藏全部建议。这个逐条核验思路参考了 [Ragas Faithfulness](https://github.com/vibrantlabsai/ragas/blob/main/docs/concepts/metrics/available_metrics/faithfulness.md)，但在线复核仍属于模型判断，同一模型的二次判断也可能出错。敏感数据环境应先按组织的数据处理要求配置脱敏或限制可查询字段。

会话保存在 MySQL 状态库中并清理 30 天前的记录。当前没有用户认证或租户隔离，`session_id` 不能用作身份校验；部署到多用户环境前需要补上认证、会话归属校验和跨进程并发控制。

## 每项 200 样本的最新实测

本轮覆盖与简历表述见 [2026-10-09 各项 200 评测](evals/reports/evaluation-each-200-20261009.md)。固定小型演示集，DeepSeek 首轮综合校验 194/200，执行及数值结果 200/200；危险 SQL 200/200、合法误拦 0/200。澄清8题、策略20条独立；历史报告样本及口径不同，不混用指标。
