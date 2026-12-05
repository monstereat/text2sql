# Text2SQL Agent Harness 架构

本文记录项目从“接口直接调模型、直接执行 SQL”重构为 Harness 分层后的设计。主要参考：

- `Agent_Harness_V3_Full_Package/Agent_Harness_V3_Guide.md`：L1-L7 分层、Model Gateway、Tool Runtime、Context Engineering、观测与评测。
- `AI_Agent_42道面试共性题_逐题详解_含架构图.md`：意图路由、错误分类、工具权限、证据约束和全链路可观测。
- [Practical Guide to Context Engineering](https://github.com/WakeUp-Jin/Practical-Guide-to-Context-Engineering)：上下文分层、工具结果裁剪、信任边界和按需加载。

## 1. 结论先行：这里不做“自由 Agent”

Text2SQL 的主路径可以确定：读 Schema → 模型生成结构化计划 → AST 安全校验 → 语义校验 → 只读执行 → 结果验证 → 可选经营建议。若把这条路径完全交给 ReAct 循环，会增加不确定性、重复工具调用和安全暴露面。

因此采用：

> **代码控制边界，模型负责非确定性规划，Tool Runtime 负责执行，Trace 负责可解释。**

本项目的“Agent Harness”不是多 Agent 平台，而是让模型参与受限业务路径的运行空间。

## 2. 系统架构总览与分层架构

### 2.1 当前系统总览

下图覆盖当前已实现的页面、在线查询链路、常用视图、存储、可观测和离线评测。实线表示在线运行调用，虚线表示横切记录或离线评测关系。

```mermaid
flowchart TB
    USER[产品 / 运营人员] --> WEB[单页查询工作台<br/>自然语言问数 / 常用数据 / 筛选 / 图表 / Excel]

    subgraph SERVICE[Python + FastAPI 应用]
        API[FastAPI 入口<br/>请求校验 / traceId / 生命周期]
        WECHAT[WeCom AIBot 适配器<br/>长连接回调 / 可选群消息轮询]
        WECOMCLI[官方 wecom-cli 子进程<br/>仅读取配置的群]
        ROUTER{资源路由}
        QUERY[问数 API 与确定性编排<br/>模板命中 / 单次修复 / 部分成功]
        SAVED[常用视图 API<br/>保存 / 运行 / 分页 / 导出]
        META[元数据 API<br/>Schema / 目录 / 历史 / Trace / Excel]

        PLANNER[Text2SQL 工作流<br/>结构化 QueryPlan / 澄清 / 最多 4 项分析]
        CONTEXT[Context Builder<br/>问题 / Schema / 语义目录 / 会话历史 / Token 预算]
        GATEWAY[LangChain Model Gateway<br/>模型路由 / 超时重试 / usage / 错误分类]
        QUERYPLAN[QueryPlan<br/>SQL + 业务查询口径]
        VALIDATE[SQL AST 安全校验<br/>Schema 与语义口径校验]
        TOOL[Tool Runtime<br/>参数校验 / allowlist / 风险策略]
        SQLTOOL[只读 SQL Tool<br/>只读连接 / 超时 / 行数上限]
        RESULT[结果整理<br/>结果形状 / 摘要 / 图表 / 查询证据]
        INSIGHT[经营建议工作流<br/>仅用户明确要求时调用<br/>建议证据复核]

        VIEWDSL[筛选 DSL 与页面配置<br/>自然语言预览 / 服务端校验]
        VIEWRUN[常用视图查询<br/>筛选 / 日期范围 / 排序 / 分页]
        SCHEMACACHE[Schema 快照与刷新]
        CATALOG[业务语义目录与 Prompt<br/>指标口径 / 查询模板]
        HISTORY[对话与查询历史适配器]
        TRACE[Metadata-only Trace<br/>进程内有界存储]
    end

    LLM[OpenAI-compatible 模型服务<br/>OpenAI / DeepSeek 等]
    BIZDB[(业务 MySQL<br/>应用查询账号只读)]
    STATEDB[(MySQL state schema<br/>会话与查询历史)]
    VIEWFILE[(data/saved_views.json<br/>共享常用视图 DSL)]
    WECOMAPI[企业微信 AIBot / 群聊消息 API]

    WEB -->|HTTP JSON| API
    API --> ROUTER
    WECOMAPI <-->|AIBot WebSocket| WECHAT
    WECHAT -->|同一查询处理器| QUERY
    WECHAT -->|按时间窗口调用| WECOMCLI
    WECOMCLI <-->|chat.messages.list| WECOMAPI
    ROUTER --> QUERY
    ROUTER --> SAVED
    ROUTER --> META
    API -. GET / 提供静态页面 .-> WEB
    API -->|HTTP 响应| WEB

    QUERY --> PLANNER
    PLANNER --> CONTEXT
    CATALOG --> CONTEXT
    HISTORY --> CONTEXT
    SCHEMACACHE --> CONTEXT
    CONTEXT --> GATEWAY
    GATEWAY --> LLM
    LLM --> GATEWAY
    GATEWAY --> QUERYPLAN
    QUERYPLAN --> VALIDATE
    VALIDATE -. 一次有界修复 .-> GATEWAY
    VALIDATE -->|通过| TOOL
    TOOL --> SQLTOOL
    SQLTOOL --> BIZDB
    BIZDB --> SQLTOOL
    SQLTOOL --> RESULT
    RESULT --> QUERY
    QUERY -->|明确请求建议| INSIGHT
    RESULT -->|成功查询结果作为依据| INSIGHT
    INSIGHT --> GATEWAY
    INSIGHT --> QUERY

    SAVED --> VIEWDSL
    VIEWDSL --> GATEWAY
    VIEWDSL -->|保存已确认 DSL| VIEWFILE
    SAVED --> VIEWRUN
    VIEWFILE -->|读取已保存 DSL| VIEWRUN
    VIEWRUN --> TOOL
    VIEWRUN -->|读取源表时间字段| SCHEMACACHE
    VIEWRUN --> SAVED

    QUERY --> API
    SAVED --> API
    META --> API

    BIZDB --> SCHEMACACHE
    META --> SCHEMACACHE
    QUERY --> HISTORY
    HISTORY --> STATEDB
    STATEDB --> HISTORY

    API -.-> TRACE
    GATEWAY -.-> TRACE
    TOOL -.-> TRACE
    TRACE --> META

群消息轮询默认关闭，启用时只查询配置的群会话 ID，并复用 AIBot 的发送者允许列表与 Text2SQL 查询处理器。真实 @ 回调使用同一 `req_id` 与 `stream.id` 先发送处理中状态，再用最终结果结束流，因此更新同一个回复气泡；轮询没有入站回调 `req_id`，只能通过主动发送接口发普通新消息。官方 CLI 查询限最近 7 天且消息不含稳定 ID，因此轮询使用有重叠的时间窗口和短期内容指纹去重，不保存群消息正文。

    subgraph OFFLINE[离线评测与回归]
        EVALCLI[scripts/evaluate.py / evaluate_harness.py]
        EVAL[app/evaluation 与 Harness 评测]
        DATASET[evals 固定题集与安全用例]
        FIXTURE[隔离 SQLite 评测夹具]
        REPORT[评测报告]
        EVALCLI --> EVAL
        DATASET --> EVAL
        EVAL --> FIXTURE
        EVAL --> REPORT
    end
    EVAL -. Live 模式使用模型 .-> GATEWAY
```

项目没有独立的多 Agent 集群：问数由 FastAPI 路由按固定边界编排，模型生成受约束的计划；SQL 必须经过安全与语义校验，再由只读工具执行。离线评测使用隔离夹具，不连接业务数据库。

### 2.2 核心问数链路

```mermaid
flowchart TB
    CLIENT[Web / API 调用方] --> MW[HTTP 接入<br/>traceId / 中间件 / 请求校验]
    MW --> WF[确定性编排 Workflow<br/>created → waiting_model → executing_tool → analyzing → terminal]

    WF --> CTX[Context Builder<br/>来源 / 信任级别 / 优先级 / Token 预算]
    CTX --> MG[LangChain Model Gateway<br/>ChatOpenAI / 超时 / 重试 / usage / 错误分类]
    MG --> PLAN[结构化 QueryPlan<br/>SQL + query_spec]

    PLAN --> POLICY[确定性策略门<br/>只读 SELECT / 行数 / 语义 / Schema]
    POLICY --> TOOLS[Tool Runtime<br/>allowlist / Pydantic 参数 / 风险等级]
    TOOLS --> DB[(业务数据库<br/>只读连接)]
    DB --> RESULT[结果校验 / 摘要 / 图表 / 证据链]
    RESULT --> WF

    WF --> INSIGHT{用户要求经营建议?}
    INSIGHT -->|是| MG
    INSIGHT -->|否| RESP[响应]
    RESULT --> RESP

    WF --> SESSION[(Session / History<br/>MySQL state schema)]
    MG --> TRACE[(Trace Store<br/>内存有界)]
    TOOLS --> TRACE
    WF --> TRACE
    TRACE --> TRACEAPI[GET /api/v1/traces/{trace_id}]

    subgraph GUARD[不可由模型绕过的边界]
      POLICY
      TOOLS
    end
```

### 2.3 与通用 L1-L7 的对应关系

| 通用层 | 本项目当前实现 | 说明 |
|---|---|---|
| L1 接入/控制面 | FastAPI、Pydantic 请求模型、会话 ID | 当前无鉴权/RBAC/租户，属于已知限制 |
| L2 编排 | `app/api/routes/query.py` 的确定性问数流程 + `WorkflowRun` 状态机 | 不采用自由工具选择循环 |
| L3 Runtime | `app/harness/workflow/state_machine.py` 显式状态迁移 | 短同步任务；尚未落库为可恢复 Run |
| L4 Context | `app/harness/context/builder.py` | 来源、信任级别、优先级、Token 预算、内容哈希 |
| L5-A Model Gateway | `app/harness/model_gateway/gateway.py`，基于 LangChain | 统一超时、重试、usage、错误分类和 prompt 版本 |
| L5-B Tool Runtime | `app/harness/tool_runtime/runtime.py`、`app/tools/readonly_sql.py` | 只读 SQL 工具、Pydantic 参数、风险等级和 allowlist |
| L6 状态/知识 | `app/infrastructure/conversations.py`、`history.py`、`saved_views.py` | MySQL 业务库与 state schema 分离；运行与运维见 `docs/MYSQL_OPERATIONS.md` |
| L7 分布式 | 暂无 | 当前同步短任务，不为了“像 Agent”而引入队列 |
| 横切可观测 | `app/harness/observability/tracer.py` | Run/Span/Event、模型/工具元数据、内容哈希 |
| 横切评测 | `tests/`、`evals/` | 保持固定数据集和报告边界 |

## 3. 一次问数请求的数据流

```mermaid
sequenceDiagram
    autonumber
    participant U as Client
    participant API as FastAPI
    participant WF as Workflow
    participant CB as ContextBuilder
    participant MG as LangChain Gateway
    participant TR as ToolRuntime
    participant DB as Read-only DB

    U->>API: POST /api/v1/query
    API->>API: 创建 traceId，标记 Workflow=created
    API->>CB: system + question + schema + catalog + history
    CB->>CB: 信任标记、优先级排序、Token 裁剪、生成 manifest
    CB-->>WF: LangChain messages + source manifest
    WF->>MG: ainvoke_text(messages, prompt_version)
    MG-->>WF: 原始模型文本、usage、latency、model
    WF->>WF: 解析 QueryPlan；失败则有限修复/返回澄清
    WF->>TR: execute_readonly_sql(schema 校验后的参数)
    TR->>TR: 再次 validate_select；风险策略与参数校验
    TR->>DB: 只读连接 + 超时 + 行数上限
    DB-->>TR: columns / rows / truncated
    TR-->>WF: Tool result + tool span
    WF->>WF: 结果结构、证据链、摘要、图表
    opt 用户明确要求经营建议
        WF->>MG: 证据分析 + 二次复核
    end
    WF-->>API: QueryResponse
    API-->>U: 响应 + X-Trace-Id
    U->>API: GET /api/v1/traces/{traceId}
    API-->>U: 元数据级 Run/Span/Event
```

## 4. 模块职责

| 文件 | 职责 | 不允许做的事 |
|---|---|---|
| `app/harness/context/builder.py` | 组装上下文、预算裁剪、来源清单、信任标记 | 不能把数据库/文档内容放进 system 消息 |
| `app/harness/model_gateway/gateway.py` | 供应商工厂、LangChain 调用/结构化输出、错误分类、usage、prompt 版本、模型角色路由 | 不解析业务意图，不执行 SQL |
| `app/domain/prompts.py` | Prompt 版本注册表和可公开元信息 | 不保存密钥或结果数据 |
| `app/domain/schema_retrieval.py` | 大 Schema 的相关表检索、外键补齐 | 不替代数据库 Schema 真源 |
| `app/harness/tool_runtime/runtime.py` | 工具注册、参数 Schema、风险/allowlist 策略、生命周期状态、结果外置 | 不接受模型自报的引擎、权限或租户 |
| `app/tools/readonly_sql.py` | 只读 SQL 工具；AST 二次校验 + 执行 | 不提供写工具 |
| `app/harness/storage/artifacts.py` | 大工具结果的受控文件 Artifact | 不通过无认证 HTTP 暴露原始结果 |
| `app/harness/storage/cache.py` | 会话读取的进程内 TTL read-through 缓存 | 不替代 MySQL 持久库真实源 |
| `app/harness/workflow/state_machine.py` | 显式状态迁移，阻止终态后的执行 | 不负责跨进程恢复（当前限制） |
| `app/harness/observability/tracer.py` | trace/span 事件、元数据、父子关系 | 默认不记录完整 Prompt、Token、结果行 |
| `app/workflows/text2sql/` | `contracts.py` 定义计划/结构化输出；`context.py` 组装模型上下文；`planner.py` 生成查询计划；`saved_view_filters.py` 解析常用视图筛选 | 不直接执行 SQL |
| `app/workflows/insights.py` | 建议生成、证据过滤、二次复核 | 不绕过 Model Gateway |
| `app/api/main.py` | FastAPI 应用、中间件与生命周期；注册资源路由 | 不承载资源路由实现 |
| `app/api/routes/query.py` | 问数请求、有限修复、结果响应 | 不绕过 SQL 工具执行模型提案 |
| `app/api/routes/saved_views.py` | 常用视图创建、列表、执行和自然语言提问端点 | 不直接信任前端提交字段/SQL |
| `app/api/routes/saved_view_filters.py` | 筛选 DSL 编译、字段类型和日期字段校验 | 不执行查询 |
| `app/api/routes/saved_view_query.py` | 常用视图查询准备、结构签名、筛选 SQL 构造 | 不承载 HTTP 响应格式 |
| `app/api/routes/sql_execution.py` | 通过 Tool Runtime 执行只读 SQL 的共同入口 | 不绕过工具策略 |
| `app/api/routes/metadata.py` | Schema、目录、Trace、工具、运行信息、历史和 Excel 导出端点 | 不承载问数业务编排 |
| `app/domain/semantic_ast.py` | SQL AST 字段、指标、表和关联元信息辅助 | 不负责整体校验决策 |
| `app/domain/semantic_filters.py` | 查询筛选与指标必需条件的 AST 匹配 | 不执行 SQL |
| `app/domain/semantic_order.py` | 排序、关联和数字字面量匹配 | 不执行 SQL |
| `app/evaluation/` | 隔离 fixture、意图/结果比较、执行和报告 | 不调用生产数据库 |
| `app/infrastructure/query_executor.py` | 数据库只读执行原语 | 不替代业务安全/语义校验 |

## 5. 关键设计决策

### 5.1 为什么用 LangChain，但不把业务校验交给 LangChain

LangChain 在本项目中只承担模型访问适配：

- `langchain-openai.ChatOpenAI` 支持 OpenAI-compatible Chat Completions，保持现有 `LLM_BASE_URL` 配置。
- LangChain 的消息类型、超时和重试能力减少供应商耦合。
- 业务 JSON 契约、SQL AST 校验、Schema、语义校验、权限和证据核验仍由项目代码负责。

这避免把“框架能力”误当成“安全边界”。

### 5.2 Context 的信任级别

`ContextSource` 带 `trust`、`priority`、`required`、`ref` 和内容哈希。规则：

1. 只有 application system prompt 进入 `SystemMessage`。
2. Schema、目录、历史、查询结果即使来自应用数据库，也以 `<data_source>` 包装后进入人类消息。
3. 当前问题优先于历史；Schema/目录优先于旧对话。
4. 超出 Token 预算时先丢低优先级上下文；必需 Schema 被截断时在 manifest 中标记。
5. Trace 只保留来源清单和 SHA256，不默认保存完整上下文。

### 5.3 Tool Runtime 的硬边界

模型只能生成 `QueryPlan`。真正执行数据库的入口只有一个：

```text
execute_readonly_sql(input, trusted ToolContext)
  → Pydantic 参数校验
  → 风险等级 allowlist 校验
  → validate_select(AST)
  → SQLAlchemy 只读连接 + 超时 + 行数上限
  → 返回结构化结果
```

`engine`、`timeout`、权限和身份由可信应用代码注入，不接受模型参数。

### 5.4 错误分类和有界重试

Model Gateway 把异常映射为稳定类别：

| 类别 | 处理 |
|---|---|
| `auth` | 停止，提示检查 Key/权限 |
| `rate_limit` | 标记可重试，由 LangChain 在配置上限内处理 |
| `timeout` / `upstream` | 标记可重试，有界退避 |
| `invalid_output` | 不盲目重试相同参数，进入领域解析/有限修复 |
| `config` | 直接失败并提示配置问题 |
| `unknown` | 记录类型，不无限重试 |

SQL 修复预算仍保持项目原有规则：每项分析最多一次确定性修复，且修复后必须重新通过 AST、语义和结果校验。

### 5.5 可观测性

每个 HTTP 请求有 `X-Trace-Id`。Trace Store 是有上限的进程内存储，记录：

- 请求 route/method/status/duration；
- Workflow 状态迁移；
- Model span：operation、prompt version、model、latency、usage、prompt hash；
- Tool span：工具名、风险、参数 hash、结果类型、错误类型；
- 不默认记录完整 Prompt、API Key、结果行或用户敏感字段。

`GET /api/v1/traces/{trace_id}` 只暴露元数据和事件时间线；`GET /api/v1/traces` 返回最近 Trace 的聚合摘要。设置 `TRACE_LOG_PATH` 后可把完成的 Trace 追加到 JSONL 并在内存窗口外继续查询；生产环境仍建议转发到 OpenTelemetry Collector。

## 6. 安全边界

- SQL 必须通过 SQLGlot AST 只读校验；Tool Runtime 再校验一次。
- 数据库连接保持只读设置、超时和行数硬上限。
- 模型输出不是指令执行权：不能选择未注册工具、不能提供数据库引擎、不能扩大系统行数上限。
- 用户问题、Schema、历史、结果都按不可信数据进入上下文。
- 经营建议先做字段/值证据校验，再做一次模型复核；复核失败时关闭建议。
- 当前没有用户登录、RBAC、租户隔离和字段脱敏；多用户部署前必须补齐。

## 7. 评测与回归

新增架构回归覆盖：

- Context 预算裁剪与跨信任边界注入隔离；
- LangChain Gateway 内容规范化、usage 提取、超时错误分类；
- Tool Runtime 未注册工具、风险工具、非法参数拒绝；
- 只读 SQL 工具执行合法查询并拒绝 DELETE；
- Workflow 终态不可逆；
- HTTP Trace 查询接口只返回元数据。

全量测试与原有 200 题 Mock、SQL 安全回归仍按项目说明执行。当前测试不能外推为生产准确率。

## 7.1 第二轮架构增强

- Model Gateway 增加 OpenAI-compatible 供应商工厂、`LLM_PLANNER_MODEL` / `LLM_INSIGHT_MODEL` 角色路由、JSON mode 与 LangChain `with_structured_output`。
- 计划、筛选字段、筛选值、经营建议和二次复核都优先使用 Pydantic 结构化输出；不支持 Tool Calling 的供应商可回退到 JSON 文本解析。
- Tool Runtime 增加 `validating → scheduled → executing → success/error` 生命周期、审批/allowlist/deny_all 策略和结果大小统计。
- 超过阈值的工具结果可选写入 Artifact 目录，Trace 只保留大小和 Artifact 引用。
- 大 Schema 按问题、指标目录、字段和外键关系检索相关表；修复轮次会把失败 SQL 引用的表纳入二次检索。
- 会话读取增加 MySQL 真源之上的进程内 TTL read-through 缓存；写入会按 session 失效。
- Trace 聚合 model/tool/token/error 指标，并支持可选 JSONL 持久化。

## 8. 尚未实现与演进方向

以下能力没有为了架构名词而强行加入：

- 异步 Run API、队列、Worker 租约和跨进程恢复；
- 多 Agent、MCP server、Sandbox 工具；
- 用户身份、RBAC、租户级上下文和字段脱敏；
- OpenTelemetry/Langfuse 外部 Trace 后端；当前仅提供可选 JSONL 持久化；
- 流式输出和前端实时 Agent 事件。

演进顺序建议：先做认证与租户隔离 → 引入持久化 Run/Event → 接 OTel → 再按真实长任务需求引入队列；每一步用失败注入和固定评测集验证收益。

## 8.1 目录与依赖边界

```text
app/
├── api/             # FastAPI app、中间件和按资源拆分的 HTTP 路由；main.py 是唯一入口
├── domain/          # schemas、SQL guard、语义校验、指标目录、Prompt、Schema 检索
├── infrastructure/  # MySQL、查询执行、历史、会话、保存视图、Excel、Schema refresh
├── workflows/       # Text2SQL 子包（契约/上下文/Planner/筛选）和经营建议等应用工作流
├── tools/           # 应用自有工具（只读 SQL）
├── harness/         # 通用上下文、模型、工具运行时、Workflow、Trace、存储工具
├── evaluation/      # 固定题集、评测执行、结果比较与报告
└── static/          # 单页前端
```

依赖方向：

- `api` 可以依赖 `workflows`、`infrastructure`、`domain`、`harness`。
- `workflows` 可以依赖 `domain`、`infrastructure`、`harness`、`tools`。
- `infrastructure` 可以依赖 `domain`、`harness` 和公共配置。
- `domain` 不依赖 `infrastructure`、`workflows`、`tools`。
- `harness` 只依赖自身和公共配置，不导入任何 Text2SQL 领域、基础设施或工具模块。
- 应用入口为 `app.api.main:app`。`app/api/routes/` 按资源组织路由；不保留旧模块路径兼容 alias。

自动化边界检查位于 `tests/test_architecture_boundaries.py`。

## 9. MySQL 运行形态

应用运行时只使用 MySQL：

- `text2sql`：业务 Schema，只授予运行账号 SELECT。
- `text2sql_state`：查询历史、会话和运行状态，授予 DML/CREATE。
- 运行时配置校验只接受 MySQL 连接串。
- 建库、最小权限、Docker 持久化和验证步骤见 `docs/MYSQL_OPERATIONS.md`。
- 自动化测试和离线评测使用隔离临时夹具，不读写运行中的 MySQL 业务库。


## 10. 代码组织约定

HTTP 接口按资源放在 `app/api/routes/`；FastAPI 实例及请求 Trace 中间件集中在 `app/api/main.py`。语义 SQL 验证拆为 AST 取值、筛选匹配、排序/关联和对外校验入口。Text2SQL 工作流按契约、上下文、计划生成和常用视图筛选解析拆分。评测包分别维护隔离题集/临时数据库、意图与结果比较、执行和报告。`app/` 根目录不保留已迁移模块的兼容别名，ASGI 入口统一为 `app.api.main:app`。
