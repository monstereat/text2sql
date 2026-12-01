# Text2SQL 运营助手｜技术实施方案 V2.0

> 用途：直接交给 AI 编码工具，在现有 Python + FastAPI Text2SQL 仓库基础上进行增量改造。
> 仓库：https://github.com/monstereat/text2sql
> 本文为目标设计及实施验收清单，取代此前五层架构版本。不是所有目标能力均已实现。

## 1. 最终架构与技术决策

**业务范围：自然语言取数、基于实际数据的分析报告、取数后的后台 Page Schema 组装与动态渲染。**

**执行模式：轻量级 Plan-and-Execute + 确定性 Workflow（Python 固定代码编排）。**

- Planner 负责查询规划、按需拆分子问题和生成 SQL；Executor 由后端代码控制。
- 普通查询直接生成一个查询计划；复合查询才拆分多个独立分析项。不额外引入复杂度分类器。
- Workflow 通过普通 Python 函数、显式状态机、条件分支和有限重试实现，不引入 LangGraph、DAG 调度器、ReAct 或多 Agent。
- 所有 SQL（模型生成、模板、修复、保存视图）统一通过安全执行入口。
- 报告和 Page Schema 都在取数及结果校验之后按需生成，不是独立的取数 Agent，也不需要重复生成 SQL。
- 默认每轮最多 4 个独立查询，改为可配置的执行预算；每个 AI 查询最多修复 2 次（首次执行不算修复）。这是本项目默认配置，不是行业标准。

### 1.1 七层主链路 + 两大横向支撑

```mermaid
flowchart TD
    U[用户输入] --> A[01 数据治理层]
    A --> B[02 记忆检索层]
    B --> C[03 查询理解与改写层]
    C --> D[04 上下文构建层]
    D --> E[05 Agent 编排层]
    E --> F[06 SQL 安全执行层]
    F --> G[07 结果生成层]
    G --> H[数据表格与图表]
    G --> I[分析报告]
    G --> J[Page Schema 组装]
    J --> K[后台页面动态渲染]
    G --> L[记忆更新]
    C -->|关键条件缺失| Q[返回澄清问题]
    D -->|指标或表关系不明确| Q
    F -->|允许修复的错误| E
    E -->|按需补充上下文| D
```

横向支撑：**基础设施（Model Gateway、数据库、存储、状态管理）**与**评测及观测（Golden Dataset、Trace、质量/成本/耗时）**。它们贯穿链路，不是末尾业务节点。

图为默认逻辑数据流。经严格匹配的已验证查询模板可走快速通道，但不能跳过授权、安全和语义校验。澄清结束本轮执行，用户补充后使用同一会话开启下一轮。错误回路受预算限制，不是自由 Agent Loop。

### 1.2 核心技术栈

| 模块 | 技术选型 | 实施原则 |
|---|---|---|
| API | Python、FastAPI、Pydantic | 沿用现有请求及响应契约 |
| 模型访问 | LangChain、ChatOpenAI、现有 Model Gateway | 统一超时、模型选择、结构化输出、usage |
| 记忆 | MySQL 会话及历史；长期记忆表按需新增 | 短期状态优先，长期偏好仅辅助 |
| 查询理解 | LLM Structured Output + Pydantic | 一次模型调用完成意图、条件提取、消指和改写 |
| Schema Linking | SQLAlchemy Schema 元数据 + 关键词/别名匹配 | 大库再扩展向量检索 |
| Semantic Layer | 现有 semantic_catalog.yaml | 唯一指标定义来源，禁止模型自造口径 |
| 表关系 | 外键元数据 + 审核过的关联关系 + BFS 路径搜索 | 补全必要中间表，不猜 JOIN |
| 知识检索 | 关键词/全文检索；按需混合检索、Reranker | 首期沿用现有检索，不强制新增向量库 |
| Context Builder | 现有 Harness Context Builder | 来源、信任、优先级、Token 预算 |
| Agent 编排 | 自定义 Planner + Python Executor + WorkflowRun | 轻量级 Plan-and-Execute |
| SQL 安全 | SQLGlot + Tool Runtime + SQLAlchemy/PyMySQL | AST、语义、只读连接、资源限制 |
| 结果及报告 | Python 确定性统计 + LLM 结构化报告 | 数值由代码或 SQL 计算，模型负责解释 |
| 页面生成 | 现有 Page DSL + 组件白名单 + Renderer | 复用保存视图与筛选 DSL，不生成任意 JS |
| 评测与观测 | pytest、现有 evals、Trace | 不强制新增第三方基础设施 |

## 2. 七层职责及实现要求

### 2.1 数据治理层（Input Governance）

输入：`QueryRequest`。输出：`NormalizedRequest` 或明确拒绝。

- 校验 question、session_id、max_rows、输出偏好等字段；处理首尾空白、空输入、无效编码和长度超限，不破坏自然语言、Unicode 或有效筛选文本。
- 用户输入、记忆、检索文档和数据库内容均不可改变系统安全策略；输入过滤不是 SQL 安全边界。
- 身份、数据范围和权限从可信服务端上下文注入，不接受 LLM 或客户端自报权限。
- 生产多用户部署前必须实现认证、会话归属及数据访问权限；现有无认证演示模式不得被描述为已支持企业租户隔离。

### 2.2 记忆检索层（Memory Retrieval）

输入：标准化请求 + 可信用户/会话标识。输出：`MemoryContext`。

| 类型 | 内容 | 处理方式 |
|---|---|---|
| 短期记忆 | 当前会话最近问题、已确认条件、查询摘要、历史结果引用 | MySQL 会话读取 + TTL 缓存；优先保留当前任务状态 |
| 长期记忆 | 经确认的用户偏好、常用报表、业务习惯、历史任务摘要 | 按用户及业务空间隔离、相关性检索、可更新/删除 |

优先级：当前明确请求 > 当前会话已确认条件 > 长期偏好。历史数据不是最新业务数据，不以记忆直接回答需要实时取数的问题。禁止将不同会话或用户的条件无授权地拼接进来。

本轮结束后保存查询摘要、确认条件、结果引用；长期记忆只保存有复用价值且允许保存的信息，不把全量结果或敏感数据无条件写入。首期保留现有短期记忆，长期记忆在认证/归属校验完成后启用；没有相关记忆时返回空上下文。

### 2.3 查询理解与改写层（Query Understanding）

输入：`NormalizedRequest + MemoryContext`。输出：`QueryIntent`。

一次 LLM 结构化调用完成意图识别、条件提取、指代消解、Query Rewrite 和必要的澄清判断。这里不做任务调度、不执行 SQL。

示例：上一轮问“今年各城市销售额”，本轮问“只看广州，再和去年同期对比”。

```json
{
  "intent": "data_query",
  "output_preferences": {"table": true, "chart": true, "report": false, "page_schema": false},
  "metrics": ["销售额"],
  "dimensions": [],
  "filters": [{"field_hint": "城市", "operator": "=", "value": "广州"}],
  "time_expression": "今年截至当前日期",
  "comparison": "去年同期",
  "rewritten_query": "查询广州今年截至当前日期的销售额，并与去年同期比较",
  "need_clarification": false,
  "clarification_question": null
}
```

- 指标和字段此时只是业务概念，后续通过指标目录、Schema 进行正式映射。
- 相对日期使用服务端当前时间与业务时区解析为明确边界，保留用户原始含义。当前问题改变历史条件时，以当前问题为准。
- 输出偏好可组合，例如同时要表格、报告和保存为后台视图；不能把 Page Schema 当成独立 SQL 查询分支。
- 缺少必要时间、统计口径或过滤条件时按业务规则澄清；不为用户未要求的可选条件强制追问。指标映射存在歧义时允许上下文构建层发起澄清。
- 保留原始问题与改写结果，防止改写导致意图丢失。解析失败按 Model Gateway 的有限错误策略处理，不伪造条件。

### 2.4 上下文构建层（Context Engineering）

输入：`QueryIntent + MemoryContext + 原始问题`。输出：`StructuredContext`。

```mermaid
flowchart TD
    A[标准化查询意图] --> B[指标匹配]
    A --> C[Schema 候选检索]
    A --> D[业务知识及历史 SQL 示例检索]
    B --> E[指标依赖表字段]
    C --> F[候选相关性筛选]
    D --> G[按需 Rerank]
    E --> H[JOIN 路径补全]
    F --> H
    H --> I[Context Builder]
    G --> I
    I --> J[Structured Context]
```

- **Schema Linking：** 小库可全量加载；大库通过表名、字段名、描述、别名及指标依赖召回。保留现有 `schema_retrieval.py` 并扩展测试。
- **Semantic Layer：** 通过指标 ID、别名、定义匹配正式指标；返回计算表达式、必要过滤条件、粒度及依赖表。沿用现有 `semantic_catalog.yaml`，按需补充维度和兼容粒度规则，不建立重复口径源。
- **Relationship Retrieval：** 从实时外键和经过审核的逻辑关联关系建立关系图，按需 BFS 查找连接路径。只有真实或已登记关系才能用于 JOIN；多条歧义路径无法确定时澄清或返回不支持。校验 JOIN 基数，避免一对多导致金额重复聚合。
- **Knowledge Retrieval：** 按需召回业务术语、数据字典、经过验证的 SQL 示例。知识和历史 SQL 仅为参考，不能覆盖当前指标口径、权限或实时 Schema。
- **Reranker：** 仅在候选知识、示例或 Schema 较多时启用；小库直接匹配即可。已确认指标依赖字段、必要 JOIN 中间表不因相关性排序被丢弃。
- **Context Builder：** 统一 Prompt 版本、信任标记、来源引用、优先级及 Token 预算；保留必要 Schema、指标和安全规则，优先压缩历史和非关键示例。必需信息无法容纳时缩小分析范围、分批处理或明确失败，不静默截断。

输出包含 `query_intent`、`matched_metrics`、`schema_snapshot`、`join_relationships`、`knowledge_refs`、`memory_context`、`context_manifest`。必要时为失败 SQL 或拆分后的分析项补充上下文。完整 Schema 和指标真源由服务端保存，校验器不依赖模型自行提供的 Schema。

### 2.5 Agent 编排层（Agent Orchestration）

输入：`StructuredContext`。输出：`QueryPlan`，并调度各查询、收集结果。

采用轻量级 Plan-and-Execute：Planner 先生成结构化查询计划，Python Executor 按计划执行。不是通用自主 Agent。

| 场景 | 策略 |
|---|---|
| 精确命中已验证模板 | 直接构造 QueryPlan，跳过模型 SQL 生成 |
| 单个指标或同粒度兼容多指标 | 优先一条 SQL |
| 不同维度、粒度或独立分析目标 | 按需拆成多个独立查询 |
| 关键条件不明确 | 澄清后重新发起查询 |
| 必须依赖前一步结果或开放式探索 | 首期不支持任意依赖调度；能等价合并为受控 SQL 则执行，否则澄清或提示能力边界 |

同粒度不等于一定能合并：需确认关联基数及指标过滤条件兼容，防止 fan-out 重复统计。

沿用现有 `QueryPlan`、`PlannedQuery`、`BusinessQuerySpec`，避免创建两套同义计划结构。计划示例（字段按现有 Pydantic 模型调整）：

```json
{
  "action": "execute",
  "queries": [
    {
      "question": "统计各城市已支付营收",
      "sql": "SELECT c.city, SUM(o.amount) AS paid_revenue FROM orders o JOIN customers c ON o.customer_id = c.id WHERE o.status = 'paid' GROUP BY c.city",
      "query_spec": {"metrics": ["paid_revenue"], "dimensions": ["customers.city"], "filters": [], "time_range": null, "order_by": [], "limit": null}
    }
  ]
}
```

示例 SQL 仅针对现有演示库 Schema，实际 SQL 以实时元数据和正式业务口径为准。

- 对计划执行 Pydantic 校验、查询项数量预算、意图覆盖检查；不允许空计划或静默漏掉用户需求。
- 默认顺序执行独立子查询；单项失败不影响其他独立项。全部失败返回明确错误；部分成功返回成功项、失败项及原因，不伪装为完整分析。
- 记录每项的查询意图、候选 SQL、实际执行 SQL、校验记录及修复次数。模型只能生成候选 SQL，不拥有数据库执行权限。
- 无需 DAG、ReAct、复杂度分类器、任务队列。现有 `WorkflowRun` 负责状态记录；执行策略通过代码分支实现。

### 2.6 SQL 安全执行层（SQL Execution Workflow）

输入：`PlannedQuery + 可信 Schema/指标目录/权限`。输出：`QueryResultSet` 或类型化错误。

每条 SQL 的固定 Workflow：

```mermaid
flowchart TD
    A[候选 SQL] --> B[AST 安全及权限校验]
    B -->|禁止操作| X[拒绝执行]
    B -->|通过| C[Schema 与业务语义校验]
    C -->|通过| D[Tool Runtime 只读执行]
    D -->|成功| E[结果结构校验]
    E -->|通过| F[返回结果及证据]
    C -->|可修复错误| R[错误分类与修复预算]
    D -->|可修复错误| R
    E -->|失败| R
    R -->|剩余预算| S[Planner 修复 SQL]
    S --> B
    R -->|预算耗尽| Y[返回失败]
    D -->|权限或不可恢复错误| Y
```

固定 Workflow 使用 Python 函数与条件分支实现，不让模型控制节点跳转。

| 检查项 | 强制要求 |
|---|---|
| AST | SQLGlot 解析单条只读查询；拒绝写操作、多语句、锁定读、SELECT INTO 及禁止的函数/系统对象 |
| 数据权限 | 只允许已授权表、字段和数据范围；服务端注入可信租户/行级约束（生产部署前完成） |
| Schema | 表字段真实存在，关联路径符合已登记关系 |
| 语义 | 指标表达式、必要过滤、时间边界、维度、排序、Limit 与原始 QuerySpec 一致 |
| Tool Runtime | 工具白名单、Pydantic 参数、可信连接、拒绝未经注册的工具 |
| 数据库 | 业务库只读账号；超时、行数、结果大小、并发限制；参数化用户值或经安全 AST 编译 |
| 结果 | 字段、类型、统计粒度、空结果/截断状态符合要求；结构通过不代表数值绝对正确 |

**有界修复规则：** 每项 AI 查询最多 2 次修复（初次 + 最多 2 次修复执行）。安全/权限违规直接拒绝；语义错误、可修复 SQL 错误及结果字段不符可修复；连接故障、限流等基础设施错误按独立的有限重试策略处理，不盲目改 SQL。模板失败不自动变成新的模型 SQL。修复必须锁定原始 QuerySpec、权限与业务口径，并重新通过全部检查。设置请求级总耗时和总模型调用预算，避免多个子查询放大成本。

实现伪代码（非完整业务代码）：

```python
async def run_query_task(task, context, budget):
    original_spec = task.query_spec.model_copy(deep=True)
    candidate = task.sql
    for attempt in range(1 + settings.sql_max_repairs):
        budget.check()
        try:
            safe_sql = validate_security(candidate, context.auth_scope)
            validate_semantics(safe_sql, original_spec, context.schema, context.catalog)
            result = await execute_readonly_tool(safe_sql, context, budget)
            validate_result(result, original_spec)
            return completed_result(result, safe_sql, original_spec, attempt)
        except RepairableQueryError as error:
            if task.mode == "template" or attempt >= settings.sql_max_repairs:
                return failed_result(error, attempt)
            candidate = await repair_sql(candidate, original_spec, error, context, budget)
        except NonRepairableQueryError as error:
            return failed_result(error, attempt)
```

落地时复用现有 `_execute_planned_query()` 与 `_execute_readonly_via_tool()` 的实现，先将布尔 `repair_attempted` 改为统一计数器，确保多种可修复错误共用同一预算。异常归类必须覆盖 AST 拒绝、数据库权限拒绝等情况，不能因错误分类放宽安全限制。同步 SQLAlchemy 查询使用现有同步接口或受控线程池；不要把阻塞数据库调用误当成异步执行。

### 2.7 结果生成层（Response Generation）

输入：已校验的 `QueryResultSet[] + QueryIntent`。输出：最终回答、表格/图表、按需报告、按需 Page Schema。

```mermaid
flowchart TD
    A[已校验查询结果] --> B[结果汇总及证据链]
    B --> C[表格与图表]
    B --> D[按需报告分析]
    B --> E[按需 Page Schema 组装]
    D --> F[报告事实与证据验证]
    E --> G[Schema 校验与组件渲染]
    C --> H[统一响应]
    F --> H
    G --> H
```

**取数结果：** 汇总各查询状态、实际 SQL、指标定义、条件、结果字段与数据截断状态。ECharts、Excel 复用现有实现；前端格式化不能改变统计值。

**分析报告：** 根据输出意图按需生成。金额、占比、增长率等使用 SQL 或确定性代码计算，LLM 只解释结果；每个事实结论绑定 `result_set_id + field + value`（必要时附行标识/计算表达式）。区分事实、推断和建议；不得将相关性说成因果。数据缺失、被截断或局部失败时显式标注限制。报告生成失败不影响已成功取数。

**Page Schema：** 必须在取数成功后生成，基于已校验的数据字段、类型和查询能力选择标题、筛选器、表格、分页、图表、建议面板、导出按钮等现有注册组件。复用 `app/domain/page_dsl.py`、保存视图和过滤 DSL，沿用当前版本契约，不另造一套渲染引擎。禁止模型输出任意 JS、动态执行代码、任意 URL 或未注册 action。新增组件必须经过类型与绑定校验。

保存视图由用户明确确认后持久化；打开视图时基于已审核 SQL/参数查询最新数据，重新进行权限、安全和 Schema 兼容性校验；翻页、排序和筛选不重新调用 Planner。报告仅在明确请求或已保存的报告意图需要刷新时调用模型。若数据库结构变化导致视图失效，提示重新确认，而不是自动放宽校验。

## 3. 模块契约与目录改造

优先复用当前目录。以下是建议增量布局，不要求为了七层逻辑架构机械创建七个服务或大规模迁移。

```text
app/
  api/main.py                    # 保持路由与响应兼容，逐步抽薄业务逻辑
  domain/
    schemas.py                   # 复用 QuerySpec 等；新增 QueryIntent、错误类型
    input_guard.py               # 新增输入治理（按需）
    schema_retrieval.py          # 扩展 Schema Linking
    semantic_layer.py            # 复用或扩展现有指标目录模块
    relationship_retrieval.py    # 新增关联路径补全（按需）
    sql_guard.py                 # 复用 AST 校验
    page_dsl.py                  # 复用 Page DSL
  workflows/
    query_understanding.py       # 新增独立查询理解模块
    context_service.py           # 领域知识检索与 ContextBuilder 组装
    text2sql.py                  # 复用 Planner、QueryPlan、SQL 生成
    query_workflow.py            # 抽取固定编排及统一执行入口
    insights.py                  # 复用报告/经营建议及证据验证
  infrastructure/
    conversations.py             # 复用会话存储
    history.py                   # 复用查询历史
    memory.py                    # 长期记忆（权限完善后按需新增）
    query_executor.py            # 复用只读数据库执行
    saved_views.py               # 复用页面持久化
  tools/readonly_sql.py          # 统一只读工具
  harness/
    context/builder.py           # 复用上下文预算与组装
    model_gateway/gateway.py      # 复用模型访问
    tool_runtime/runtime.py      # 复用工具治理
    workflow/state_machine.py    # 复用状态机
    observability/tracer.py       # 复用 Trace
```

新增文件名可根据实际仓库调整；如已有等价模块，扩展原模块。禁止重复实现 Model Gateway、SQL Guard 或 Tool Runtime。Harness 不应依赖 Text2SQL 业务模块。

统一数据契约：`NormalizedRequest → MemoryContext → QueryIntent → StructuredContext → QueryPlan → QueryResultSet[] → QueryResponse`。每个阶段保留原始问题、trace_id、session_id 和可信权限上下文的必要引用。页面 DSL 沿用现有契约；新增字段应向后兼容。

## 4. 配置、状态与可观测性

以下为目标配置，具体命名与现有 `.env.example` 对齐：

| 配置 | 建议默认值/策略 |
|---|---|
| `QUERY_MAX_ANALYSES` | 4，可配置，设置服务端硬上限 |
| `SQL_MAX_REPAIRS` | 2，每个 AI 查询共享修复次数 |
| `QUERY_TIMEOUT_SECONDS`、`QUERY_MAX_ROWS` | 沿用现有配置 |
| `REQUEST_DEADLINE_SECONDS` | 请求级截止时间，结合模型/数据库超时设定 |
| `CONTEXT_MAX_INPUT_TOKENS` | 沿用现有预算 |
| `SCHEMA_CONTEXT_MAX_TABLES` | 沿用现有预算，保障必要关系不被错误裁剪 |
| `LONG_TERM_MEMORY_ENABLED` | 默认 false，认证及隔离完成后启用 |
| `RERANK_ENABLED` | 默认 false，大规模候选检索时按评测启用 |

状态沿用 `created / waiting_model / executing_tool / analyzing / waiting_user / partial / completed / failed`，必要时扩展事件粒度而非为每个函数增加状态。终态不可继续执行；澄清后开启新请求。短同步任务无需引入 Redis Checkpoint、消息队列、分布式 Worker。

Trace 至少记录各阶段耗时、模型调用次数、Token usage（提供方实际返回时）、检索来源、查询项数量、模板命中、校验失败类型、修复次数及终态。默认不记录密钥、完整 Prompt 或敏感结果。报告、Page Schema 分别记录生成及校验事件。生产环境保护 Trace 和历史接口。

## 5. AI 实施任务清单（按顺序执行）

### P0：核对现状并建立安全基线

- [ ] 阅读 README、`docs/ARCHITECTURE.md`、`app/api/main.py`、`app/workflows/text2sql.py`、现有测试与评测报告，确认当前分支及接口契约。
- [ ] 运行现有测试、mock 评测和安全评测，记录基线；不修改生产业务数据库。
- [ ] 核查所有 SQL 入口是否经过统一安全执行，包括模板、修复、保存视图、分页和导出取数路径。
- [ ] 明确认证、会话归属、数据权限缺口；演示模式与生产部署条件分开。

### P1：建立固定 Workflow 与修复预算

- [ ] 将 API 中的编排逻辑按需抽取到 `query_workflow.py`，保留现有接口和响应格式。
- [ ] 保留 Template 快速通道、结构化 Planner、独立子查询顺序执行与部分成功能力。
- [ ] 将每项修复次数从当前最多 1 次改成可配置的最多 2 次；增加请求总预算。
- [ ] 区分安全拒绝、业务语义失败、可修复执行异常、基础设施异常；测试修复后重新走完整校验。

### P2：记忆、查询理解与上下文构建

- [ ] 完善输入治理与可信请求上下文，复用现有会话读取及写入。
- [ ] 新增 QueryIntent Pydantic 契约；一次模型调用完成查询理解、指代消解和改写，避免 Planner 重复提取同一意图。
- [ ] 接入已有 Schema 检索、指标目录和 Context Builder；保持指标真源唯一。
- [ ] 改进 JOIN 补全及指标依赖保护，覆盖多跳关系、歧义路径、聚合基数风险和 Token 预算不足。
- [ ] Planner 消费结构化意图与上下文；普通查询不拆分，同粒度兼容指标优先合并，复杂独立分析按需拆分。
- [ ] 长期记忆、混合检索及 Reranker 均按业务需求、数据规模和评测收益启用，不作为基础取数阻塞项。

### P3：统一结果生成

- [ ] 统一 QueryResultSet、证据链、成功/失败/截断状态。
- [ ] 保留表格、图表、Excel，按用户意图生成分析报告；验证事实与证据关联。
- [ ] 在取数后组装 Page Schema，复用现有 DSL、保存视图和 Renderer；增加组件、动作、字段绑定校验。
- [ ] 验证保存视图重新取最新数据时不重复调用 Planner，且权限和安全约束仍生效。

### P4：评测与交付

- [ ] 补齐下表验收测试，并按现有评测口径执行回归。
- [ ] 更新 README、架构文档、配置示例、模块契约和评测说明。
- [ ] 输出变更文件清单、测试命令、实测结果、尚未实现能力及已知风险。不得伪造测试成功或生产准确率。

## 6. 验收标准

| 验收场景 | 预期行为 |
|---|---|
| 空输入/超长输入 | 明确拒绝，不进入模型及 SQL 执行 |
| 多轮追问“只看广州” | 正确继承仍有效的前文条件 |
| 当前要求与历史偏好冲突 | 当前明确条件优先 |
| 指标口径或 JOIN 路径不明确 | 澄清或返回不支持，不猜测 |
| 高频模板精确命中 | 不调用 SQL Planner，仍执行全部必要校验 |
| 简单取数/兼容多指标 | 优先单条 SQL；结果符合 QuerySpec |
| 不同粒度的复合分析 | 按需拆分独立项，不超过任务预算 |
| 不支持的依赖型探索 | 说明能力边界，不静默遗漏问题 |
| 大 Schema 与必要中间表 | 必须保留指标依赖与有效 JOIN 路径 |
| 危险 SQL / 未授权访问 | 拒绝且不执行，不因修复放宽约束 |
| 可修复错误连续出现 | 同一查询最多修复 2 次；每次完整校验 |
| 一个分析项失败 | 其他独立项正常返回，标注失败项 |
| 全部分析失败 | 返回失败状态，不生成无数据依据的报告 |
| 报告数值无对应证据 | 删除不支持的主张或报告不可用 |
| 结果截断 | 明确范围限制，不用截断样本代表全量 |
| 页面生成 | 仅在成功取数后使用允许的组件与字段绑定 |
| 页面包含未注册 action/任意脚本 | 校验拒绝 |
| 保存视图翻页、筛选 | 无 Planner 调用，查询最新数据并重新安全校验 |
| 跨用户会话/记忆访问 | 在启用多用户模式时拒绝未授权访问 |

评测指标：执行成功率、结果正确率、意图匹配率、业务语义通过率、危险 SQL 拦截率、合法 SQL 误拦率、澄清准确性、报告证据支持率、Page Schema 合法率、P95 延迟、实际 Token 消耗及修复率。使用同一测试集和口径比较改造前后结果。安全测试要求所有定义的危险样例被阻断；其他指标不得未经实测直接宣称提升。

已有回归命令（执行前核对当前仓库脚本参数）：

```bash
pytest -q
python scripts/evaluate.py --mode mock
python scripts/evaluate.py --mode mock --safety-only
python scripts/evaluate_harness.py
```

需要配置模型后再执行 live 评测，明确其是否覆盖完整 API 工作流、修复、会话、报告与页面生成。固定小型演示库评测不能外推到生产数据准确率。

## 7. 已有实现与目标改造的边界

以下基于此前检查过的仓库源码与 README，实施前以当前分支重新核对为准。

| 能力 | 此前确认状态 | 目标 |
|---|---|---|
| 会话、历史查询 | 已有 | 复用并完善权限 |
| 独立查询理解与改写 | Planner 内部承担部分职责 | 拆为结构化模块 |
| 长期记忆 | 未完整实现 | 按需新增，默认关闭 |
| Schema Linking / 指标目录 | 已有基础能力 | 完善关系与检索治理 |
| Context Builder / Model Gateway | 已有 | 复用 |
| QueryPlan / 独立子查询 | 已有，最多 4 项 | 配置化、按需合并与拆分 |
| Workflow 状态机 | 已有 | 固定 Python 编排，不引入 DAG |
| SQL 安全与语义校验 | 已有 | 统一入口并完善权限与资源限制 |
| SQL 修复 | 每项最多 1 次 | 改为最多 2 次 |
| 报告分析与证据链 | 已有基础能力 | 完善报告结构及证据校验 |
| Page DSL / 保存视图 | 已有 | 统一到取数后结果生成流程 |
| 向量检索、Reranker、多跳关系 | 未完整实现 | 有实际需求时扩展 |
| 认证与租户隔离 | 此前版本尚未完整实现 | 多用户部署前必需 |

## 8. 交给编码 AI 的执行指令

在现有仓库进行增量改造，严格按照 P0 → P4 推进。先复用已有实现，再补齐缺失能力；每完成一个任务先运行相关测试，再推进下一项。保持 API、会话、保存视图、Page DSL 与历史数据兼容；涉及数据库结构调整时提供独立迁移方案，不改写业务库生产数据。

禁止为体现 Agent 概念引入 LangGraph、DAG 调度器、自由 ReAct、Multi-Agent、分布式队列或额外向量数据库。任何新增依赖必须能对应实际缺失能力，说明收益和取舍。以测试结果与验收标准判断是否完成，不以创建文件或画出架构图作为完成依据。

**最终原则：模型负责理解和规划，Python 固定 Workflow 负责受控执行；先取数并校验，再生成报告及后台 Page Schema。**
