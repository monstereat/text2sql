# Text2SQL

Python + FastAPI 自然语言查数应用。支持业务语义目录、多轮澄清、结构化查询意图、OpenAI 兼容模型生成 SQL、AST 安全校验、SQL 语义验证与一次有界修复、结果正确性评测、查询证据链、ECharts 图表、证据型经营建议和查询历史。

## 快速开始

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
python scripts/init_demo_db.py
```

在 `.env` 中配置 `LLM_API_KEY` 和 `LLM_MODEL`，然后启动：

```bash
uvicorn app.main:app --reload
```

打开 `http://127.0.0.1:8000/docs` 查看接口文档。打开 `http://127.0.0.1:8000/` 使用单页查询界面，支持自然语言提问、澄清追问、结果摘要、SQL 和数据表格、ECharts 图表、查询历史。一个问题可包含最多 4 项不同指标/维度分析，每项分别展示 SQL、证据、图表和结果；某项失败时其他成功结果仍会显示。图表加载完成后可点击“下载 PNG”保存 2 倍分辨率图片。结果区的“保存为标签”可将已校验的查询加入页面常用视图；点击标签后直接执行保存的只读 SQL，不再调用模型。常用视图支持全文搜索、字段筛选、排序和服务端分页，筛选范围是该查询实际输出的字段。标签存于 `data/saved_views.json`，当前无登录设计下为项目实例共享。需要指定图表时，在问题中加“用折线图/柱状图/饼图展示”，例如“按日期统计每天销售额，用折线图展示”。写“只看表格”或“不要图表”可隐藏图表。ECharts 6.0.0 从 jsDelivr 按需加载，因此浏览器需要可访问该 CDN；加载失败时表格仍可用。

## API

- `GET /health`：健康检查。
- `GET /api/v1/schema`：读取已配置数据库的表、字段和外键关系。
- `GET /api/v1/catalog`：读取业务指标与固定查询模板。
- `POST /api/v1/query`：自然语言生成并执行只读 SQL，返回结构化 `query_spec` 证据、逐项 `semantic_checks`、SQL、数据行、摘要和可选图表；明确请求营销/经营建议时，`evidence` 会附带建议引用的实际结果字段和值；不完整问题会返回澄清问题。
- `GET /api/v1/saved-views`：列出无登录共享的常用查询标签。
- `POST /api/v1/saved-views`：二次执行并校验查询，保存为常用标签。
- `POST /api/v1/saved-views/{id}/run`：按参数执行保存视图，支持限定字段筛选、关键词搜索、白名单排序和分页；每次执行重新检查只读 SQL 与语义。
- `GET /api/v1/history?limit=20`：读取最近查询记录。

查询请求示例：

```json
{"question":"各城市的客户数量是多少？","max_rows":50,"session_id":"optional-existing-session-id"}
```

要生成经营建议，可在问题中明确提出，例如“统计各城市已支付金额并给出营销建议”。也可以在同一个问题里要求多项分析，例如“统计总营收、按客户统计订单数、展示每日营收趋势，并按城市统计订单数，最后给出营销建议”；每项分析独立执行，建议汇总成功结果并标记证据来源。建议只在查询成功后生成；普通查数不会额外调用分析模型。图表支持折线、柱状和饼图，多数值字段会作为多系列展示；行数较多时可在图中缩放查看。

## 配置

复制 `.env.example` 为 `.env` 后按需设置：

- `DATABASE_URL`：待查询数据库。SQLite 默认 `sqlite:///./data/demo.db`。
- `QUERY_HISTORY_URL`：查询历史库，默认独立的本地 SQLite 文件。
- `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`：OpenAI 兼容 Chat Completions API。
- `QUERY_TIMEOUT_SECONDS`、`QUERY_MAX_ROWS`：查询超时和默认行数上限。
- `QUERY_REGISTRY_PATH`：业务指标和高频查询模板 YAML 文件路径。
- `SEMANTIC_CATALOG_PATH`：业务术语、指标口径、关系和示例 YAML 文件路径。

PostgreSQL 和 MySQL 驱动为可选依赖，分别安装 `pip install -e '.[postgres]'` 或 `pip install -e '.[mysql]'`。

高频问题可在 `query_registry.yaml` 中配置为固定 SQL 模板，通过 `match_phrases` 完整匹配问题后直接执行，避免带额外筛选条件的问题误用静态模板；其他问题走模型生成 SQL 的长尾路径。修改 YAML 后重启服务以重新加载目录。

模型计划需为每个分析项返回独立 SQL 和 `query_spec`，字段包含指标、维度、时间范围、显式筛选、排序和用户指定的行数；单个复合问题最多执行 4 项。SQL 执行前会用 SQLGlot 检查指标表达式、目录要求的指标过滤、维度分组、业务表关系、时间边界、排序和行数；每项分析的语义校验、数据库执行或结果字段校验失败时，各自最多修复一次，修复必须保留原始 `query_spec`。模板查询也使用目录内的结构化意图，并经过相同的语义校验。

## 离线评测

```bash
python scripts/evaluate.py --mode mock
python scripts/evaluate.py --mode live --report evals/reports/live.json
```

`mock` 使用固定 SQL 校验评测管线，默认不调用模型；`live` 使用已配置模型生成 SQL。评测会在临时 SQLite 数据库运行，不连接 `DATABASE_URL`。题集覆盖聚合、筛选、分组排序、关联和时间条件；安全题集覆盖写入/DDL、多语句、`SELECT INTO`、危险 CTE、锁定读取及正常只读查询。

题集包含 16 个业务查询，覆盖聚合、筛选、分组、关联、时间边界和 Top-N；每题可携带预期结构化意图。报告包含执行成功率、预期字段结果正确率、结构化意图输出率、SQL-spec 规则通过率、危险 SQL 拦截率和安全 SQL 误拦率，并提供逐类别、逐题结果及语义失败原因。预期字段结果正确率比较预期字段的值与行顺序，忽略额外投影列；额外字段是否偏离题意由意图匹配指标单独报告。SQL-spec 规则通过率仅说明 SQL 满足模型生成的 query_spec 和目录规则，不代表该 query_spec 一定符合用户问题。Mock 使用固定 SQL 和预期意图验证评测管线，不能代表模型准确率；Live 调用配置的模型，结果通过与固定演示库的预期结果比较得出，不宜外推到其他数据库或业务数据。
`evals/insight_intent_cases.jsonl` 固定测试经营建议意图识别，`tests/test_insights.py` 检查依据字段和值是否能在查询结果中找到。

## 安全边界

执行前使用 SQLGlot 解析并拒绝非单条 `SELECT`、写入语句、锁定读取及 `SELECT INTO`，并强制行数上限。SQLite、PostgreSQL、MySQL 执行层启用只读保护和查询超时；生产环境仍应使用只读数据库账号。高精度 Decimal 以字符串返回以避免精度损失。

用户明确请求营销/经营建议时，最多 25 行查询结果会发送给 `.env` 中配置的模型进行分析；建议必须引用结果中的字段和值。敏感数据环境应先按组织的数据处理要求配置脱敏或限制可查询字段。

会话保存在本地 SQLite 中并清理 30 天前的记录。当前没有用户认证或租户隔离，`session_id` 不能用作身份校验；部署到多用户环境前需要补上认证、会话归属校验和跨进程并发控制。
