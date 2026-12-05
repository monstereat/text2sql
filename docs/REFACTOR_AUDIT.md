# 对照《上下文工程实践指南》的重构审计

审计对象：

- 站点：<https://wakeup-jin.github.io/Practical-Guide-to-Context-Engineering/>
- 对照页面：上下文工程、Harness Engineering、Agent 后端设计、Tool 管理、工具权限、Skill、记忆、会话存储、结构化输出、LLM 模块、上下文管理、压缩调度、Token 压缩、Agent 形态、Agent 评估、RAG。

结论先说：本项目是 **Text2SQL 垂直应用**，不是通用自主 Agent。应该吸收上下文分层、工具边界、结构化输出、压缩调度和评估；不应为了“像 Agent”而强上多 Agent、Skill、长期记忆、Redis/WAL 或 Browser/Bash。

## 1. 总表

| 指南模块 | 本项目当前状态 | 本轮处理 | 后续优先级 |
|---|---|---|---|
| 上下文工程七类上下文 | 已有 ContextBuilder、信任级别、优先级、Token 预算 | 增加 `ContextKind`、protected、历史摘要、预算利用率 | P1：上下文冲突检测 |
| Harness Engineering | 有确定性 Workflow、Tool Runtime、Trace | 增加显式工具状态和工具定义 API | P1：持久化 Run/Event |
| Agent 后端四模块 | LLM、Tool、Context、Workflow 已分层 | 已将 HTTP 路由、语义校验、Text2SQL 工作流和评测器按职责拆分，保持既有架构边界 | 已进入本轮重构 |
| LLM 模块 | LangChain ChatOpenAI Gateway、超时、重试、usage、错误分类 | 增加供应商工厂、角色路由、JSON mode、Pydantic structured output | P1：成本估算与模型降级 |
| 工具管理 | allowlist、Pydantic 参数、只读 SQL 工具 | 增加工具生命周期、版本/分类/审批/并发元数据、结果大小与可选 Artifact | P1：Artifact 回查工具 |
| 工具权限 | 只读工具自动执行，高风险工具拒绝 | 增加 `read_only/auto/deny_all` 模式、allowlist 和审批请求状态 | P2：可视化审批面板、会话级批准 |
| Skill 系统 | 未实现 | 判定为暂不适用 | P3：仅在出现动态领域包时实现 |
| 用户记忆 | 只有 Session/查询历史，没有长期用户记忆 | 不改 | P3：有明确个性化需求再做 |
| 会话存储 | MySQL state schema、30 天清理 | 增加可配置会话 URL、进程内 TTL read-through 缓存；暂不引入 Redis/WAL | P2：存储接口抽象、多后端降级 |
| 结构化输出 | 提示词 JSON + Pydantic 校验 | JSON mode + LangChain structured output + Pydantic 二次校验 | P1：全部输出统一 structured output |
| 上下文管理 | 有预算、丢弃低优先级、摘要旧历史 | 增加确定性会话摘要、工具/来源 kind、预算利用率 | P1：JSON 结构级裁剪与冲突检测 |
| 压缩调度 | 历史超预算时保留最近并摘要旧消息 | 增加工具结果大小统计和可选 Artifact 外置；尚未做 Artifact 回查 | P2：模型摘要与 read_artifact 工具 |
| Token 压缩策略 | 字符/token 估算、最近消息优先 | 记录利用率 | P2：中间移除/最旧移除对比策略 |
| 单/多 Agent | 单 Agent + 确定性工作流 | 明确不引入多 Agent | 已完成架构判断 |
| Agent 评估 | 200 问数、420 安全、建议意图、Trace 行为测试 | 增加独立 Harness 行为评测脚本、固定 Mock 计划、80/20 稳定拆分 | P1：故障注入与 tool sequence 数据集 |
| RAG | 无文档 RAG | 增加大 Schema 的确定性检索和裁剪 | P1：语义/混合 Schema Linking |
| 搜索代理/Browser/Kairos | 不适用 | 不做 | 不适用 |

## 2. 七类上下文逐项对照

| 上下文类型 | 指南要求 | 本项目实现 | 差距 |
|---|---|---|---|
| 系统提示词 | 版本化、不可被数据覆盖 | Prompt version 写入 Trace；只有 system role | 还没有 Prompt 配置中心/灰度 |
| 相关上下文 | Schema、业务知识、检索结果 | 小 Schema 全量；大 Schema 按问题/目录/外键裁剪 | 没有 embedding/hybrid schema linking |
| 用户记忆 | 偏好、画像、可纠错、TTL | 暂无 | 当前不是个性化助手，暂不引入 |
| 工具定义和输出 | 工具描述、参数 Schema、结果裁剪 | ToolSpec + Pydantic + JSON Schema + 状态事件 | 还没有完整结果 Artifact/回查 |
| 会话历史 | 近期原文 + 旧历史摘要 | 最近消息优先；超预算旧消息生成确定性摘要 | 摘要未采用 LLM，不保留引用回查 |
| 结构化输出 | JSON mode、Schema 校验、解析失败处理 | LangChain JSON mode + Pydantic/业务解析 | 未用 `with_structured_output` 强约束全部模型 |
| 用户输入 | 当前问题最高优先级、不可被历史覆盖 | 当前问题 protected；历史标记 untrusted | 输入级风险分类仍较轻 |

## 3. 模块逐项审计

### 3.1 上下文工程

已实现：

- `ContextSource` 带 `trust/priority/required/protected/kind`。
- 只有系统策略进入 `SystemMessage`。
- 数据上下文用 `<data_source>` 隔离。
- Token 预算不足时先丢低优先级来源。
- 旧会话超过预算时，先保留最近消息，再把更旧消息压缩成确定性摘要。
- 记录来源 manifest、内容哈希、预算利用率和压缩统计。

仍可重构：

1. 用 LangChain `trim_messages` 或自定义 TokenBudget 统一消息裁剪。
2. 对 JSON 工具结果做结构级裁剪，而不是截断成不完整 JSON。
3. 为摘要保留 `history_ref`，允许模型按需回查原文。
4. 增加“冲突来源”标记，例如 Schema 与目录对同一字段描述不一致。

### 3.2 LLM 模块

已实现：

- 模型访问统一走 `LangChainModelGateway`。
- `ChatOpenAI` 适配 OpenAI-compatible 接口。
- 超时、有界重试、usage、延迟、模型名、prompt version。
- 模型错误分类：auth/rate_limit/timeout/upstream/invalid_output/config/unknown。
- 新增 `LLM_JSON_MODE`：支持时通过 `response_format={"type":"json_object"}` 提升 JSON 稳定性。

仍可重构：

1. 供应商工厂：openai-compatible、anthropic、ollama、gemini 分 Provider Adapter。
2. 模型路由：按任务选择便宜模型/强模型。
3. 成本估算与 Token 预算联动。
4. 用 `with_structured_output(PydanticSchema)` 替代手写 JSON 提取。
5. 流式输出与取消。

### 3.3 工具管理与权限

已实现：

- Tool Runtime allowlist；未注册工具直接拒绝。
- Pydantic 参数校验；错误信息可读。
- 只读 SQL 工具在工具内部再次做 AST 校验。
- 工具执行产生 trace span，并记录 validating/scheduled/executing/success/error 状态。
- ToolSpec 增加 version、category、concurrency_safe、requires_approval。
- 新增 `GET /api/v1/tools` 返回模型安全工具定义。

仍可重构：

1. 工具结果裁剪：超过 N 字符写 Artifact，只向模型返回摘要 + ArtifactRef。
2. `allow/deny/ask` 配置文件与审批 API；当前所有写工具直接拒绝。
3. 工具调用幂等键；只读 SQL 暂时不需要，但未来写工具必须。
4. 工具参数修复反馈：把 ToolInputError 回填模型并限制一次修复。
5. 并发安全标记目前只是元数据，ToolRuntime 还没有调度器。

### 3.4 Skill 系统

指南核心是“发现 → 解析 → 渐进式披露 → 压缩保护”。

本项目判断：**暂不引入**。原因是当前领域能力主要是固定 SQL 安全、语义目录和提示词规则，没有多领域动态技能包；强行做 Skill 会增加无用加载链路。

未来触发条件：

- 出现多个业务域，各自需要不同查询规范/报表模板。
- 需要从项目目录动态加载领域说明、脚本、参考资料。
- 需要把某些 Skill 输出标记为 protected，避免压缩。

### 3.5 用户记忆与会话存储

当前：

- Session 历史在独立 MySQL state schema。
- 查询历史在独立 MySQL state schema。
- 保存视图在 JSON 文件。
- 30 天清理会话。
- 没有 Redis 缓存、WAL、多后端降级。

判断：当前单实例、同步、短任务场景不需要 Redis/WAL。真正需要先做的是：

1. 抽出 `SessionStore` 接口，MySQL 作为默认后端。
2. 引入可选 read-through/write-through 缓存，不改变业务调用方。
3. 多实例前，再考虑 Redis + 持久库 + WAL。
4. 添加会话归属校验和认证；否则多租户设计没有意义。

### 3.6 结构化输出与输出成本

已实现：

- JSON mode 可选开启。
- 领域侧仍用 Pydantic 和业务规则二次校验。
- 解析失败有明确错误，不直接信任模型。

仍可重构：

- `QueryPlan` 改为 Pydantic 响应模型，使用 LangChain structured output。
- 对模型输出使用 `JsonOutputParser`，统一 Markdown 围栏和错误处理。
- 对结果表格等大输出，未来走 TSV/列式 JSON 可能更省 Token；当前模型输出主要是 SQL 计划，收益有限。

### 3.7 上下文压缩调度

已实现：

- 先裁剪可选来源，再裁剪历史。
- 最近消息优先保留。
- 旧消息生成确定性摘要。
- 记录哪些来源被 omitted，以及摘要是否纳入。
- 系统、当前问题、Schema、目录、修复上下文为 protected/required。

尚未实现：

1. 工具输出统一 2000 字符阈值。
2. 大结果写 Artifact 文件，模型通过引用按需读取。
3. 中间移除 / 最旧移除 / 混合策略对比。
4. 用模型做高保真摘要，并保留原文引用。
5. 压缩后显式提醒模型“某些历史已被压缩”。

### 3.8 Agent 形态

判断：继续使用**单 Agent + 确定性工作流**。

理由：

- Text2SQL 主路径稳定，不需要模型自由选择控制流。
- 多 Agent 会增加上下文隔离、格式一致性和 Token 成本。
- 当前并行项是多个 SQL 分析，不是多个独立探索方向，不需要子 Agent。
- 未来只有在“多数据源探索/诊断”且证明单 Agent 效果不足时，才引入 Supervisor + Workers。

### 3.9 Agent 评估

现有：

- 200 道执行类问数题、8 道澄清/Schema 边界、420 条安全回归。
- 意图、结果、SQL-spec、安全指标。
- 新增 trace 行为断言：workflow 状态迁移、tool span、只读风险元和工具定义 API。

差距：

1. 没有开发集/留存集显式拆分。
2. 没有工具调用行为数据集（expected tool sequence/count）。
3. 没有故障注入评测：模型超时、JSON 错误、工具失败、Trace 不可用。
4. 没有持久化评测报告中的 Prompt/Model/Tool 版本快照。
5. LLM-as-Judge 仅用于建议复核，没有做人工校准集。

建议下一阶段：

- 在 `evals/harness_cases.jsonl` 定义输入、期望 workflow 状态、期望工具序列、禁止工具、期望错误类别。
- 将开发集/留存集按固定 hash 拆分，写入报告指纹。
- 增加故障注入：429、timeout、invalid JSON、数据库错误。
- CI 中同时跑结果评测和行为评测。

### 3.10 RAG / 检索

本项目不是文档问答，但 Schema 本身就是“相关上下文”。本轮已加入大 Schema 的确定性裁剪：

- 小库仍全量传 Schema，保持原有行为。
- 大库按问题词、指标目录、表名/字段名和外键关系选择相关表。
- Trace 记录入选/省略表数量和选择原因。

仍可重构：

- 语义 Schema Linking：embedding + 关键词混合检索。
- 指标别名与表关系图联合召回。
- 对选择结果做一次“Schema 自检”，确认查询字段是否都在入选表内。
- 当模型引用省略表时触发二次检索，而不是直接失败。

## 4. 第一轮实际改动

| 文件 | 改动 |
|---|---|
| `app/harness/contracts.py` | 七类 ContextKind、工具生命周期状态、ContextSource 元数据 |
| `app/harness/context/builder.py` | 确定性历史摘要、protected/kind manifest、压缩统计、预算利用率 |
| `app/harness/model_gateway/gateway.py` | LangChain JSON mode、`response_format` 绑定 |
| `app/harness/tool_runtime/runtime.py` | 工具状态事件、version/category/concurrency/approval 元数据 |
| `app/tools/readonly_sql.py` | 只读 SQL 工具规范升级 |
| `app/domain/schema_retrieval.py` | 大 Schema 的相关表检索和外键补齐 |
| `app/workflows/text2sql.py` | Schema 裁剪接入、上下文 kind/protected 标记 |
| `app/workflows/insights.py` | 证据上下文 kind/protected 标记 |
| `app/api/main.py` | `GET /api/v1/tools` |
| `tests/test_harness_architecture.py` | Schema 检索、历史摘要、JSON mode、工具定义、Trace 行为回归 |

## 4.1 第二轮已实现功能

| 能力 | 实现 |
|---|---|
| OpenAI-compatible 供应商工厂 | `openai/openrouter/deepseek/qwen/ollama/lmstudio`；按 provider 解析 URL 与 Key 环境变量 |
| 模型角色路由 | `LLM_PLANNER_MODEL` / `LLM_INSIGHT_MODEL`；Trace 记录 `model_role` |
| Structured Output | Planner、筛选字段、筛选值、经营建议、二次复核优先使用 `with_structured_output`；不支持时按错误类别回退 JSON 文本 |
| JSON mode fallback | 兼容服务拒绝 `response_format` 时，同一次调用可回退到普通文本模式并记录 Trace |
| Prompt 注册表 | 5 个 Prompt 版本与输出 Schema 通过 `/api/v1/runtime` 暴露，不暴露 Prompt 正文 |
| 大 Schema 检索 | 超预算按问题、指标、字段、外键选择相关表；修复轮次把失败 SQL 中的表纳入二次检索 |
| 会话缓存 | MySQL 真源 + 进程内 TTL read-through；按 session 失效，测试/多实例不会把缓存当真源 |
| Tool 生命周期 | validating/scheduled/executing/success/error/awaiting_approval |
| Tool Policy | read_only/auto/deny_all + allowlist + approval metadata |
| Artifact 外置 | 超大工具结果可写 `ARTIFACT_DIR`；Trace 记录大小和 ArtifactRef，不暴露原始内容 |
| Trace 控制面 | 最近 Trace 列表、model/tool/token/error 聚合、可选 JSONL 持久化、跨内存窗口查询 |
| 运行控制面 API | `/api/v1/runtime`、`/api/v1/tools`、`/api/v1/traces` |
| Harness 行为评测 | `scripts/evaluate_harness.py` + `evals/harness_cases.jsonl` 验证 workflow/tool/安全行为 |
| 数据拆分 | 问数题按 SHA256(id) 稳定拆为 development/holdout 并分别报告 |
| 分层目录 | `api/domain/infrastructure/workflows/tools/harness/evaluation`；各功能使用正式模块路径，已移除旧兼容 alias；Harness 边界由自动测试约束 |

新增文件：`app/harness/storage/artifacts.py`、`app/harness/storage/cache.py`、`app/domain/prompts.py`、`app/domain/schema_retrieval.py`、`scripts/evaluate_harness.py`、`evals/harness_cases.jsonl`。修改重点：`app/harness/model_gateway/gateway.py`、`app/harness/context/builder.py`、`app/harness/tool_runtime/runtime.py`、`app/harness/observability/tracer.py`、`app/infrastructure/conversations.py`、`app/workflows/text2sql/`、`app/workflows/insights.py`、`app/api/main.py`、`app/evaluation/`。

## 5. 下一阶段建议

### P0：安全与正确性

- 大 Schema 自检：模型 SQL 只能引用入选 Schema；缺失时自动二次检索。
- Artifact 回查工具与按需读取，避免模型只能看到摘要。
- 故障注入测试：模型超时、429、非法 JSON、工具错误、结构化输出降级。
- 会话缓存的一致性/并发回归。

### P1：可运营性

- Run/Event 持久化，支持崩溃恢复和审计。
- `SessionStore` 接口化，保留 MySQL 默认实现。
- Prompt/Model/Tool 版本快照写入评测报告。
- Agent 行为数据集和开发集/留存集拆分。

### P2：规模化

- Anthropic/Gemini 专用适配器与模型降级链。
- Redis read/write-through 会话缓存。
- 语义/混合 Schema Linking。
- 多实例限流、配额和队列。

### 暂不做

- 多 Agent 自由协作。
- Skill 动态加载。
- 长期用户记忆。
- Browser/Bash/Sandbox 工具。
- 为通用性引入 MCP Server。

这些能力只有在真实需求、失败注入和评估证据同时出现时再引入。


## 6. 代码模块化整理（2026-10-30）

本轮只整理目录与函数职责，不改变现有业务分层、API 路径、请求/响应契约或数据库结构。FastAPI 入口 `app/api/main.py` 只负责应用生命周期、Trace 中间件和路由注册；HTTP 处理按查询、常用视图和元数据资源归档。语义校验拆分为 AST 辅助、筛选、排序/关联及公共校验模块；Text2SQL 拆分为契约、上下文、计划生成和标签筛选；离线评测拆分为 fixture、比较、执行、报告和入口编排。因项目尚未上线，移除旧顶层 import alias，所有生产代码、脚本和测试改用 canonical 模块。

验证结果：866 项 pytest 通过；Ruff、Python 编译、`git diff --check`、Wheel 构建、208 题 Mock 和 3 项 Harness 行为评测通过。具体评测边界及安全分母已记录于 `ROADMAP.md`。

## 7. 企业微信群聊纯文本提及

群聊机器人真实提及由 AIBot WebSocket 回调处理；复制发送的纯文本 `@tosql` 不会触发该回调，因此增加可选官方 CLI 轮询适配器。轮询默认关闭，只查询显式配置的群 ID，并复用现有用户允许列表、Text2SQL 查询处理器和 AIBot 消息发送确认。真实回调使用同一 `req_id` 和 `stream.id` 先发 `finish=false` 的处理中内容，再发 `finish=true` 的完整结果，以原位更新回复气泡；轮询消息没有回调请求上下文，仍以主动消息发送。

CLI 消息接口没有稳定消息 ID且只提供最近 7 天记录。实现使用重叠时间窗口、发送人/时间/正文指纹及 WebSocket 与轮询间的短期指纹去重；相同发送人短时间重复发送完全相同的内容存在误合并可能。消息正文只在内存中处理，不写入应用日志或项目存储。实时企业微信联调仍需在已授权的 CLI 配置和目标群上验证。
