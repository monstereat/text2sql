# ROADMAP

## 当前阶段

Phase 42：接入企微群消息轮询——代码已实现，静态检查通过，目标群联调待完成

## 已完成

- [x] Phase 40：核对企业微信智能机器人接收消息协议，群聊文本仅在真实 @ 机器人的消息中触发回调；复制的 `@tosql` 纯文本不会送达长连接。README 已说明在群聊先从提及候选中选机器人，再粘贴问题正文。平台未提供普通群消息回调，因此服务端无法单独补出该能力。
- [x] Phase 41：官方 `wecom-cli` 可用独立 `WECOM_CLI_CONFIG_DIR` 保存机器人凭证；tosql Bot ID 绑定验证通过，目标群消息接口返回近期记录。该阶段确认了纯文本提及的轮询读取路径。

- [x] Phase 39：按企业微信 SDK 的确认帧匹配方式等待 `aibot_respond_msg` / `aibot_send_msg` 确认，修正最终消息的 `req_id` 与请求体字段；MySQL format/pyformat 无参数查询转义字面量 `%`，使 `DATE_FORMAT(..., '%Y-%m')` 可正常执行。错误日志只记录异常类型与代码位置，不记录问题文本或密钥。

- [x] Phase 38：群消息支持 `@tosql` 前缀并保留 `@rag` 兼容；为 `websockets` 自动代理补充 `python-socks[asyncio]` 项目依赖，增加连接启动与订阅状态日志。企业微信订阅握手返回 `errcode=0`。

- [x] Phase 37：`WECOM_ALLOWED_USER_IDS=*` 时允许所有向机器人发送消息的账号使用；留空继续拒绝全部消息，普通逗号分隔 UserID 白名单行为不变。README 与 `.env.example` 已说明全员模式。

- [x] Phase 36：迁入企业微信 AIBot WebSocket 长连接、订阅、心跳、断线重连、欢迎/快速回复、消息去重和 UserID 白名单；通过 FastAPI lifespan 调用现有只读 Text2SQL 查询，为每个用户/群隔离会话，并异步返回最多 5 行结果及证据型分析。机器人默认关闭，未接入外部证券行情源或业务库写入。

- [x] 对齐运营助手技术实施方案：AI 查询单项修复预算改为 `SQL_MAX_REPAIRS` 可配置（默认 2），修复预算在语义、执行和结果结构错误间共享，修复 SQL 重新通过安全与语义校验；`tests/test_query_v2.py` 10 项通过，Ruff 与 `git diff --check` 通过。

- [x] Phase 34：FastAPI 入口按资源拆分路由；语义校验拆为 AST、筛选、排序/关联与公共入口；Text2SQL 拆为契约、上下文、Planner 和筛选解析；评测拆为 fixture、比较、执行和报告。删除未上线项目的旧顶层 import alias，统一生产、测试和脚本的 canonical 导入路径。

- [x] Phase 33：最近查询列表项限制在侧栏宽度内，问题最多显示两行；悬停查看完整问题，键盘聚焦有清晰提示。
- [x] Phase 33：最近 50 条历史仅在前端展示时按去除首尾空格后的问题合并，显示最近一次执行状态和重复次数，最多呈现 8 项；不改动历史记录。
- [x] Phase 35：补充覆盖单页前端、FastAPI 路由、Text2SQL/常用视图、Harness、MySQL 存储、Trace 与离线评测的系统总览架构图，并标明当前单工作流边界。

- [x] 建立项目约定与目录规范，并将架构参考文档放入项目根目录。
- [x] Phase 1：FastAPI Text2SQL API、Schema 读取、查询模板、SQL 安全执行、历史和 SQLite 示例库。
- [x] Phase 2：业务语义目录、多轮澄清与会话、一次 SQL 修复、摘要与图表建议。
- [x] Phase 2：固定题集、隔离临时 SQLite 评测器、执行/结果/安全拦截/安全误拦四项指标。
- [x] Phase 3：FastAPI 托管单页查询界面，支持问题示例、连续追问、SQL/结果展示、图表建议和查询历史。
- [x] Phase 4：明确请求时基于查询结果生成经营建议，校验证据字段和值，空/不足数据时返回限制说明。
- [x] Phase 4：页面展示分析结果和数据缺口；固定意图集与分析生成单测覆盖触发、澄清延续、依据校验和失败降级。
- [x] Phase 5：单页结果图表改用按需加载的 ECharts，支持多指标柱状/折线对比、饼图和长结果缩放；用户可用关键词指定图表或选择仅看表格，表格结果默认保留。
- [x] Phase 6：模型和查询模板输出结构化业务意图，覆盖指标、维度、时间范围、筛选、排序与行数限制。
- [x] Phase 6：SQL 执行前校验完整指标表达式、必需复合过滤、维度字段归属与聚合粒度、主查询直接业务关联、时间边界、排序和行数；过滤检查避免 OR/CASE 绕过，关联过滤考虑外连接语义。
- [x] Phase 6：语义失败、数据库执行失败或结果字段不匹配共享一次修复预算，修复后保持原始查询意图并重新校验。
- [x] Phase 6：响应与会话上下文保存指标口径、结构化意图、语义检查、SQL、结果摘要和建议证据，页面可展开核验。
- [x] Phase 6：固定评测扩充至 16 个业务题；报告分开显示预期字段结果、结构化意图、SQL-spec 规则、执行结果和 SQL 安全指标，并记录 Mock 与 Live 的适用边界。
- [x] Phase 6：补充语义回归用例，覆盖 OR/CASE 与复合过滤、限定字段错表、COUNT(*) 冒充 DISTINCT 或可空列计数、LEFT JOIN 与子查询关联误放行、LIKE 模式和单日时间边界。
- [x] Phase 7：模型可将复合问题拆分为最多 4 项独立查询；每项单独执行 SQL 安全检查、语义校验、一次修复、结果摘要、图表和证据链。
- [x] Phase 7：单页界面为每项分析分别展示图表、结果表、SQL 和校验依据；单项失败时保留其他成功结果并标记部分完成。
- [x] Phase 7：营销建议汇总成功分析结果，证据校验要求字段和值真实存在；多项分析的建议依据标注来源分析。
- [x] Phase 7：为多项计划解析、最多 4 项边界、逐项结果、部分失败和跨分析证据来源添加回归测试。
- [x] Phase 8：每张 ECharts 图表提供独立 PNG 下载，导出使用 2 倍分辨率和白色背景；图表就绪后启用按钮，加载失败时保留表格并禁用导出。
- [x] Phase 9：自然语言查询结果可经过二次只读执行和语义校验后保存为共享标签，配置保存在 `data/saved_views.json`，不新增数据库表或登录权限。
- [x] Phase 9：点击标签直接执行保存 SQL，不调用模型；支持关键词搜索、输出列筛选、白名单排序和服务端分页，每次执行重新校验 SQL 和业务语义。
- [x] Phase 9：常用视图标签在主界面可见，支持桌面和移动宽度；保存、列表、过滤分页、参数注入防护与未知字段拒绝均有 API 回归测试。
- [x] Phase 9：结果卡片兼容从首项结果或响应顶层读取查询证据，确保旧版响应结构下仍展示保存标签入口。
- [x] Phase 9：常用视图新增日期字段、开始日期和结束日期筛选；只允许筛选查询输出中的日期字段，结束日期包含当天。
- [x] Phase 9：保存标签时可用自然语言描述可筛选字段；服务端将描述映射到查询输出列，校验后固化带版本的筛选 DSL，标签运行阶段不调用模型。
- [x] Phase 9：标签筛选工具栏改为单一字段选择器；根据字段类型切换文本/数值条件或日期起止范围，排序字段按 DSL 白名单展示和校验。
- [x] Phase 9：标签保存前增加自然语言筛选配置预览；预览只验证并返回 DSL 草稿，不写入文件，用户确认后携带 DSL 保存，服务端重新验证输出列、类型和操作符。
- [x] Phase 9：常用视图界面按 DSL 展示多个筛选控件，文本/数值条件和多个日期范围可与关键词搜索组合；后端用绑定参数按 AND 条件执行。
- [x] Phase 10：查询结果导出 `.xlsx`，复合查询的成功分析项分别写入工作表；常用视图按当前筛选条件导出全部匹配行（最多 1000 行），文本单元格作为字符串写入以避免公式执行。
- [x] Phase 10：Text2SQL 按实时 Schema 返回用户要求的创建/更新时间字段；筛选 DSL 日期类型识别兼容 `date`、`datetime`、ISO 日期时间字符串及空结果的常见时间列名。
- [x] Phase 11：语义目录增加维度中文展示名；查询结果表格、常用视图表头、筛选字段名、排序选项和 Excel 列标题使用中文描述，原始列名继续用于结果取值和查询操作。
- [x] Phase 12：将常用数据视图放入左侧“常用数据”导航组，作为可点击菜单项；移除主查询区重复入口，并在窄屏下提供横向滚动的菜单。菜单采用独立边框容器、列表项悬停态和选中态，强化导航层级。
- [x] Phase 13：选中常用视图后，顶部输入框转为针对当前结果表的自然语言筛选；LLM 仅解析已配置 DSL 中的字段、类型与操作符，后端校验后以绑定参数执行，展示筛选口径及结果。未选中常用视图时保留普通 Text2SQL 查询；上下文提示、输入占位文案及按钮同步说明当前模式。
- [x] Phase 14：常用视图运行时根据数据库 Schema 和保存 SQL 引用的源表，自动发现日期/时间字段；用语义目录展示中文字段名，不把日期字段写死在单个标签 DSL。聚合查询将日期范围应用于聚合前的源数据，保留原有结果列和聚合粒度。

- [x] Phase 15：固定问数题集扩至 100 题（84 单查询、8 复合、8 澄清／Schema 边界），92 道执行类问题对应 105 个黄金 SQL 分析项；黄金值、列与排序在隔离 SQLite 实际执行核验。
- [x] Phase 15：SQL 安全集扩至危险 50、合法 SELECT 50；修复 SELECT 内 `load_extension`／`writefile` 函数漏拦，覆盖嵌套、引号和大小写等变体，函数名作为数据不误拦。
- [x] Phase 15：评测报告支持复合题逐项结果、澄清独立分母、无序多重集／容差／别名比较、分题型指标、题集指纹、模型和耗时；CLI 支持过滤、并发及失败退出码，不混用 Mock 和模型效果。
- [x] Phase 15：独立复核修正列别名、聚合排序、IN 顺序和无界时间评分边界；纠正四题未明确的输出字段／次排序后完成正式 Live，保留首轮诊断和历史 16 题报告。

- [x] Phase 15：补充全局测试历史隔离 fixture，API 回归使用独立内存查询／会话库；344 项全量回归后本地运行文件指纹保持不变。

- [x] Phase 16：模型提示纳入 Pydantic 意图 Schema，明确 filters 结构／操作符、聚合输出别名、主键语义链接、复合约束归属及无口径／无上下文澄清；保留严格解析并支持标准不等号 <> 的规范化。
- [x] Phase 16：SQL 语义校验接受完整等价聚合排序和同一投影日期粒度排序；补充反例，错误聚合、字段、变换及方向仍拒绝。
- [x] Phase 16：同题集、同模型完成两次有实际调整的 Live 复测，保留全部报告。最新执行／结果均 92/92，意图 91/92、SQL-spec 91/92、综合 90/92、澄清 8/8；记录剩余两题边界及面试说明，不以此保证生产准确率。

- [x] Phase 17：SQL 回归扩至 200 条（80 危险行为、20 策略／非法输入边界、100 合法 SELECT），每条记录 purpose；自然语言题集仍为 100 题，不混为 200 项业务需求。
- [x] Phase 17：100 条合法 SQL 在临时库核验原 SQL／重写 SQL 的列、结果、多重集／顺序及有效 LIMIT；80 条危险 AST 探针不执行，策略边界与危险行为独立分母。
- [x] Phase 17：捕获 TokenError，未闭合字符串等输入可控拒绝；新增安全专项 CLI，v3 报告区分危险、策略边界和全部应拒绝项，保持默认模式兼容。
- [x] Phase 17：安全专项 200/200，通过危险 80/80、边界 20/20，合法误拦 0/100；462 项 pytest、Ruff、编译与 diff 检查通过，完成面试覆盖说明。

- [x] Phase 18：执行类问数 200 题＋8 澄清（172 单查询、28 复合、238黄金分析项），危险与合法 SQL 各 200＋20策略边界；原100问数／200 SQL字节前缀保留，黄金值及原／重写结果隔离验证。
- [x] Phase 19：表、字段、外键和源日期字段只依据实时数据库 Schema；指标口径集中到 `semantic_catalog.yaml`，固定查询模板集中到 `query_registry.yaml`，移除重复结构、指标定义和重复提示上下文。
- [x] Phase 20：应用启动时扫描并缓存数据库 Schema；请求复用内存快照，数据库结构变更后通过 `POST /api/v1/schema/refresh` 手动重新扫描并更新。
- [x] Phase 21：补充迁移后缓存同步命令；支持逐个刷新单进程实例，失败时返回非零状态，文档明确迁移归属服务、全实例滚动重启和多 worker 的处理方式。
- [x] Phase 22：经营建议先由代码核对证据字段和值，再让模型拆分事实主张并逐条比对结果；建议、证据或主张未完整通过复核时不展示该建议。
- [x] Phase 23：保存常用视图时，筛选描述可留空；空描述直接保存并展示原查询全部结果，保留全文搜索、默认字段筛选、排序和分页；有描述时仍需先预览确认。
- [x] Phase 24：常用视图运行时不重复校验已保存的业务意图；仍校验只读 SQL、安全筛选 DSL 和实际输出字段结构，并查询最新数据。保存阶段及 Text2SQL 分析生成链路保留语义校验。
- [x] Phase 25：Schema 缓存默认 5 分钟 TTL，过期后在下次读取时自动重扫；保留手动立即刷新接口。
- [x] Phase 25：新保存的常用视图记录 SQL 引用源表的列名和数据库类型；运行时对比当前 Schema，变化时返回 422 提示重新保存。经用户授权，已为 4 个历史视图回填签名，其他字段保持不变。
- [x] Phase 26：仅对保存时明确要求建议的常用视图，在首次打开或筛选结果变化后基于最新数据重生成并核验证据；其他视图只按保存 SQL 和 DSL 查询。翻页和 Excel 导出跳过模型调用，建议生成失败不影响查询结果。
- [x] Phase 27：常用视图 DSL 描述整页组件树、受限数据绑定、页面初始状态和白名单动作；浏览器通过固定组件注册表渲染标题、筛选、表格、分页、建议和导出，旧筛选 DSL 读取时兼容包装为默认页面。
- [x] Phase 28：新增 `app/harness/` 分层：Context Builder 对来源、信任级别、优先级和 Token 预算做确定性裁剪；所有模型调用改由 LangChain `ChatOpenAI` Model Gateway 统一处理超时、有界重试、usage 和错误分类。
- [x] Phase 28：模型生成的 SQL 只能通过 Tool Runtime 的 allowlisted 只读工具执行；工具使用 Pydantic 参数 Schema、风险等级、AST 二次校验、trusted engine context 和 metadata-only span。
- [x] Phase 28：问数主链路加入显式 Workflow 状态机、HTTP `X-Trace-Id`、进程内有界 Trace Store 和 `/api/v1/traces/{trace_id}`；默认不记录完整 Prompt、密钥或结果行。
- [x] Phase 28：新增架构文档 `docs/ARCHITECTURE.md`，说明 LangChain、Context、Tool、Workflow、Trace 与用户提供 Harness/Context Engineering 资料的对应关系和当前边界。
- [x] Phase 29：Model Gateway 升级为 OpenAI-compatible 供应商工厂，支持 openai/openrouter/deepseek/qwen/ollama/lmstudio；新增 planner/insight 模型角色路由、JSON mode、`with_structured_output` 和 JSON mode 自动回退。
- [x] Phase 29：Planner、筛选字段、筛选值、经营建议和二次复核接入 Pydantic 结构化输出；新增 Prompt 版本注册表并通过 `/api/v1/runtime` 暴露元数据。
- [x] Phase 29：Tool Runtime 增加 validating/awaiting_approval/scheduled/executing/success/error 生命周期、read_only/auto/deny_all 策略、allowlist、结果大小统计和可选 Artifact 外置。
- [x] Phase 29：Context Builder 增加七类 ContextKind、protected 来源、确定性历史摘要、预算利用率；大 Schema 支持问题/指标/外键相关表检索，修复轮次纳入失败 SQL 引用表。
- [x] Phase 29：会话存储增加可配置连接串和进程内 TTL read-through 缓存；Trace 增加 model/tool/token/error 聚合、最近列表和可选 JSONL 持久化。
- [x] Phase 29：新增 `evals/harness_cases.jsonl` 与 `scripts/evaluate_harness.py`，固定 Mock 计划验证 workflow、tool 选择、调用次数和危险 SQL 阻断；问数评测增加稳定 80/20 development/holdout 指标。
- [x] Phase 30：完成历史 SQLite 数据到 MySQL `text2sql` 与 `text2sql_state` 的一次性迁移，迁移过程校验源/目标行数；完成后源 SQLite 数据与一次性迁移工具均已移除。
- [x] Phase 30：MySQL 迁移使用 utf8mb4；业务库运行账号只有 SELECT，状态库拥有 DML/CREATE 权限；本地 MySQL 使用 Docker named volume `text2sql_mysql_data` 持久化。
- [x] Phase 31：运行时配置增加 MySQL-only 校验，`DATABASE_URL`、`QUERY_HISTORY_URL`、`CONVERSATIONS_URL` 均只接受 MySQL 连接串。
- [x] Phase 31：删除本地 SQLite 数据库文件、`scripts/init_demo_db.py`、一次性 SQLite→MySQL 迁移脚本及其运维文档；新增 `docs/MYSQL_OPERATIONS.md`。
- [x] Phase 31：数据库、历史和会话运行时连接层移除 SQLite 分支，统一使用 MySQL 连接池参数 `pool_pre_ping` 与 `pool_recycle`。
- [x] Phase 31：`pymysql` 从可选依赖提升为运行必需依赖；保存视图继续按 MySQL Schema 签名运行。
- [x] Phase 31：删除 SQLite 运行默认值后，`/health`、`/api/v1/schema`、历史读取、保存视图执行和模板查询在 MySQL 上冒烟通过。
- [x] Phase 32：目录重组为 `api/domain/infrastructure/workflows/tools/harness`；`app/main.py` 改为 `app.api.main` 兼容入口。
- [x] Phase 32：`app/harness/` 拆成 `context/model_gateway/tool_runtime/workflow/observability/storage` 子包，禁止导入 domain/infrastructure/workflows/tools。
- [x] Phase 32：Text2SQL 专用的只读 SQL 工具移入 `app/tools/`，Prompt 注册表和 Schema 检索移入 `app/domain/`，避免通用 Harness 反向依赖业务层。
- [x] Phase 32：旧模块路径保留 `sys.modules` 兼容 alias，既完成目录迁移，也保持测试和旧调用方 monkeypatch 语义不变。
- [x] Phase 32：新增 `tests/test_architecture_boundaries.py` 自动检查 Harness/Domain 依赖方向和兼容入口。
- [x] Phase 30：迁移后自动重算 `data/saved_views.json` 中 4 个保存视图的 MySQL Schema 签名；`.env` 已切换到 MySQL 连接串，应用 `/api/v1/schema`、历史读取和保存视图执行验证通过。
- [x] Phase 30：整理 MySQL 运行与运维说明，记录建库、最小权限、Docker 持久化和验证步骤。
- [x] Phase 18：修复未绑定 SQL 字面量冒号被 text 当参数，以及 SQLite JSON_EXTRACT 重写导致标量类型变化；真实绑定与原生 JSON 箭头语义保持。
- [x] Phase 18：834 项回归通过；正式 Live 执行与结果 200/200、意图195/200、SQL-spec199/200、综合194/200、澄清8/8；危险200/200、合法误拦0/200、策略20/20。保留六个规范／校验失败及边界，不外推生产准确率。

## 进行中

- [ ] 扩充真实经营建议 live 评测集，进一步测量建议质量与依据一致性。
- [ ] Phase 42：轮询仅读取显式配置群，识别以 `@tosql` 开头的文本，复用用户白名单和查询处理器；真实 @ 回调通过同一流式回复气泡替换最终结果。Ruff、Python 编译、`git diff --check` 已通过，目标群实际收发行为待联调。

## 待办

- [ ] 进一步验证意图排序完整性、条件聚合与目录口径的严格边界，并用更丰富数据／独立未见题目及完整 API 一次修复流程进行评测。
- [ ] 用户身份、RBAC、租户隔离和字段脱敏。
- [ ] 流式输出。
- [ ] 持久化 OpenTelemetry/Langfuse Trace、Metrics 与跨域 RCA；当前只有进程内 metadata-only Trace。

## 阻塞

- 无。

## 最近验证

- Phase 36（2026-12-05）：878 项 pytest 全部通过；Ruff、Python 编译和 `git diff --check` 通过；Harness 行为评测 3/3，Mock 查询 200/200、澄清 8/8、SQL 安全 420/420。新增机器人协议与查询闭环 7 项、行情分析意图回归 4 项。完整套件使用已获准网络访问加载缺失的 tiktoken 公共编码文件；真实企业微信账号联调未运行，需由部署环境配置凭据和 UserID 白名单。
- Phase 37（2026-12-05）：新增 `*` 全员发送者模式回归；879 项 pytest、Ruff、Python 编译、Harness 行为评测 3/3 和 `git diff --check` 通过。真实企业微信账号联调尚未运行。
- Phase 38（2026-12-05）：`@tosql` 前缀回归、SOCKS 代理依赖与连接日志验证；880 项 pytest、Ruff、Python 编译、Harness 3/3、`git diff --check` 通过。真实订阅握手 `errcode=0`，`/health` 返回 200；群内发送和最终回复待用户验证。
- Phase 39（2026-12-05）：882 项 pytest、Ruff、Python 编译、Harness 3/3、`git diff --check` 通过；本地 API 对“按月份统计销售额并分析变化”返回 HTTP 200，确认 MySQL `%Y-%m` 执行问题已修复。重启后企业微信订阅日志为 accepted，待新群消息确认最终回包。
- Phase 40（2026-12-05）：企业微信回调日志确认当前 BotID 收到群聊消息且最终回复获确认；协议文档列出的群聊触发场景要求 @ 智能机器人，不包含普通群文本。README 已补充真实提及与复制文本的区别；`git diff --check` 通过。
- Phase 41（2026-12-05）：tosql CLI 凭证加密写入 `~/.config/wecom/tosql`，本机 Bot ID 比对通过；目标群会话查询成功，群消息读取返回 13 条近期文本记录，仅统计数量与时间，未输出正文。该阶段完成官方 CLI 读取能力确认。
- Phase 42（2026-12-05）：群聊纯文本 `@tosql` 轮询已接入；真实 @ 回调改为同一流式回复气泡更新最终结果。`ruff check .`、Python 编译、`git diff --check` 通过。未跑测试套件；目标群收发与查询闭环待联调。

- 问答文档易读性调整：为第 4–10 题分别添加一句记忆总结；`git diff --check` 通过。
- 新增 `Text2SQL_运营助手_问题解答.md`：依据当前 Planner、SQL AST/语义/结果校验、权限边界和评测实现，回答运营助手 query 构建、安全与幻觉、意图识别、复合意图和非查询需求；`git diff --check` 通过。

- Phase 35（2026-11-19）文档检查：系统总览图对照当前目录和模块职责绘制；`git diff --check` 通过。未运行测试套件（本次仅修改架构文档）。

- Phase 34（2026-10-30）：866 项 pytest 通过；`ruff check .`、`compileall`、`git diff --check` 通过。Mock 固定集 208 题全部通过（执行类 200/200、澄清 8/8），SQL 安全集 420/420（危险行为 200/200、策略边界 20/20、合法 SQL 误拦 0/200）；Harness 行为评测 3/3。Wheel 构建成功，确认新子包均被打入且旧扁平模块未进入包；Mock 只验证评测管线，不代表 Live 模型准确率。

- Phase 33 页面脚本 `node --check` 与 `git diff --check` 通过。浏览器页面正常加载；当前本地历史接口 `/api/v1/history?limit=50` 返回 HTTP 500，未能用真实记录完成侧栏效果复核。未执行测试套件。

- `.venv/bin/pytest -q`：88 项通过；有一条 Starlette/httpx 弃用提示。
- `.venv/bin/ruff check .`、`.venv/bin/python -m compileall -q app scripts`、`node --check`（页面内联脚本）：通过。
- 常用数据视图入口修复后，服务返回的页面已包含顶层证据兼容逻辑；以上 Python 检查和 Mock 评测重新通过。
- 浏览器端重新提交“按城市统计已支付订单数，按数量从多到少排列”，结果中已确认“保存为标签”显示在“生成的 SQL”标题右侧，无需重启服务。
- Phase 9 筛选“应用”按钮改为显式点击处理，同时保留回车提交；浏览器验证输入 Beijing 后结果从 2 行变为 1 行，清空后恢复 2 行。测试 84 项、Ruff 和页面脚本语法检查通过。
- 日期范围筛选 API 回归验证覆盖结束日完整包含、非日期字段拒绝和反向日期范围拒绝；浏览器确认当前“已支付数量”视图无日期输出列时提示不可按时间筛选。
- 图表 PNG 导出页面脚本检查及本地服务 `/health`：通过。
- 常用视图 API 测试：保存后可不经模型查询；关键词/数值筛选、排序、服务端分页通过；恶意筛选值按参数处理，未知筛选字段被拒绝。
- 常用视图 DSL 回归：自然语言字段映射、字段类型及操作符固化、未配置字段拒绝通过；页面 HTML 和 JavaScript 语法检查通过。
- 本地服务运行验证：`/health`、新版页面和已保存视图执行均返回 HTTP 200；标签返回 DSL 筛选字段，前端不再渲染独立的重复时间字段选择器。
- DSL 预览与组合筛选回归：预览不写入标签、确认后复用已预览 DSL、DSL 篡改拒绝、多字段筛选及日期范围与文本条件组合均通过；本地服务组合筛选返回预期 1 行。
- Excel 导出回归：多工作表 `.xlsx` 结构、数值与时间值、公式样式文本安全写入和重复工作表名处理通过；日期类型识别覆盖 `date`/`datetime` 及空结果。演示库有 `orders.created_at`，没有 `updated_at`；更新时间仅在连接的数据库 Schema 实际提供时可查询。
- 本地导出 API 与页面验证：`/api/v1/export/xlsx` 返回正确 Excel MIME 和有效工作簿；查询结果和常用视图均显示导出入口；全量回归 88 项通过，Ruff、编译及页面脚本检查通过。
- 中文字段展示验证：语义目录 API 返回 `customers.city → 城市`、`paid_order_count → 已支付订单数`；表格渲染按字段标签展示，Excel 导出测试确认中文表头写入工作簿。
- `.venv/bin/python scripts/evaluate.py --mode mock`：执行、预期字段结果、结构化意图、意图匹配和 SQL-spec 规则均 16/16；危险 SQL 拦截 10/10；安全 SQL 误拦 0/4；无失败。该 Mock 结果只验证固定评测管线，不代表模型准确率。
- 本地服务真实复合问题冒烟：模型拆分并执行 4 项查询，4/4 成功；日营收生成折线图、城市订单生成柱状图。小型演示数据不足以支撑营销建议，系统按设计返回 `insufficient_data`，未展示推断性建议。
- `python scripts/evaluate.py --mode live --report evals/reports/live.json`：演示 SQLite 固定题集执行 16/16、预期字段结果 16/16、结构化意图 16/16、意图匹配 15/16、SQL-spec 规则 16/16、危险 SQL 拦截 10/10、安全 SQL 误拦 0/4。唯一意图偏差为金额筛选题额外输出字段；该 Live 结果不代表生产库准确率。
- 本机运行服务 `GET /` 与 `/health`：均返回 HTTP 200，健康状态为 `ok`。
- Phase 12 页面检查：保存视图入口仅位于侧栏，浏览器重新加载后显示已有“已支付数量”“订单总数是多少？”菜单项；侧栏复用现有视图加载事件处理。`pytest` 88 项通过，Ruff、Python 编译和内联 JavaScript 语法检查通过；本地 `GET /` 返回 200。
- Phase 12 视觉强化：常用数据组改为带边框的菜单容器，条目增加圆点、箭头和悬停/选中状态；桌面 Chrome 页面已确认导航项位于左侧查询导航中。
- Phase 13 回归验证：Mock 模型解析城市、数值与日期条件后，只返回所选常用视图中的匹配行；对 DSL 未配置字段拒绝执行。`pytest` 90 项通过，Ruff、Python 编译、页面内联脚本检查通过，本地 `GET /` 返回 200。真实模型服务的筛选解析尚未进行 Live 评测。
- Phase 14 根因确认：数据库 Schema 有 `orders.created_at`，原“已支付数量”标签只输出聚合列，旧筛选配置因此漏掉了源日期字段。现由运行时按 SQL 涉及的表自动发现日期列，语义目录给出“客户创建时间”“订单创建时间”等中文标签；聚合前以参数化日期范围筛选，结果列和聚合粒度不变。
- Phase 14 验证：`pytest` 91 项通过，Ruff、Python 编译及内联 JavaScript 检查通过。运行服务返回“已支付数量”的源日期字段为 `customers.created_at` 与 `orders.created_at`，订单时间筛选 2026-09-05 至 2026-09-09 返回 Shanghai=1、Beijing=1，结果仍只有原来的城市和已支付订单数列。

- Phase 15（2026-10-08）最终验证：344 项 pytest 通过（1 条既有 Starlette/httpx 弃用提示），Ruff、Python 编译、git diff --check 通过。正式 Mock：执行／结果／意图／综合均 92/92，澄清 8/8，安全拦截 50/50、合法误拦 0/50；Mock 仅验证回归管线。
- Phase 15 正式 Live 复核：deepseek-flash 在固定小型 SQLite 演示库的首轮计划中，执行 88/92、结果正确 88/92、意图匹配 87/92、SQL-spec 84/92、综合 83/92、澄清 6/8；SQL 策略拦截 50/50、合法误拦 0/50。完整报告 `evals/reports/live-expanded-20261008-reviewed.json`，摘要 `evals/reports/evaluation-expanded-20261008.md`；有真实失败，命令按设计退出 1，不把 Mock 或演示结果外推为生产准确率。

- Phase 15 测试副作用说明：前两次全量回归暴露既有 API 测试未隔离历史持久化，写入了本地 `query_history.db`／`conversations.db` 的测试历史。现已修正隔离并复测，历史记录未自动清理；`.env`、共享视图配置与业务演示库保持本轮开始时内容。

- Phase 16（2026-10-08）验证：358 项 pytest 通过，Ruff、编译及 diff 检查通过；Mock 执行／结果／意图／综合 92/92，澄清 8/8，危险 50/50、合法误拦 0/50。两次 Live 的题集指纹与前轮正式复核一致，本轮运行文件指纹保持不变。
- Phase 16 最新 Live `live-quality-final-20261008.json`：首轮执行与结果正确 92/92，意图与 SQL-spec 91/92，综合 90/92，澄清 8/8，安全 50/50 与误拦 0/50。剩余 paid-revenue-trend 缺意图排序、group-paid-count-revenue-city 条件聚合不符合目录 WHERE 口径；报告仍退出 1。面试与前后对照见 `evals/reports/text2sql-quality-interview-20261008.md`。

- Phase 17（2026-10-08）验证：安全专项 200/200（危险 80/80、边界 20/20、合法误拦 0/100），原／重写 SQL 结果与 LIMIT 检查通过；安全相关 267 项及全量 462 项 pytest 通过（1 条既有弃用提示），Ruff、编译与 diff 检查通过。机器报告 `evals/reports/sql-safety-200-20261008.json`，测试范围与面试说明 `evals/reports/sql-safety-200-interview-20261008.md`。根集合查询等合法只读能力边界单列，不算攻击拦截；没有新增 Live 调用。

- Phase 18（2026-10-09）：834 项 pytest（1条既有弃用提示）、Ruff、编译与diff检查通过；Mock各项执行类200/200、澄清8/8，安全420/420。正式Live `live-each-200-20261009.json` 完整完成但综合194/200按设计exit1；覆盖、六题失败归因及可用简历文本见 `evals/reports/evaluation-each-200-20261009.md`。本轮runtime/.env指纹不变，旧数据集内容及旧报告保留。

- 核心代码注释验证：补充并通俗化整理问数主链路、单项修复、只读执行、常用视图筛选和结果证据说明；834 项 pytest、Ruff、Python 编译、Mock 评测及 `git diff --check` 均通过。
- 模块新手注释验证（2026-10-15）：为 `app/sql_guard.py`、`database.py`、`query_executor.py`、`history.py`、`conversations.py`、`saved_views.py`、`semantic_layer.py`、`config.py`、`query_registry.py`、`demo_data.py` 补充中文 docstring 与注释（仅新增说明，5 个类原有冗余 `pass` 占位符随 docstring 移除）；`python -m py_compile` 与 `ruff check .` 通过。
- Phase 19 验证（2026-10-15）：833 项 pytest、Ruff、Python 编译、内联 JavaScript 语法与 `git diff --check` 通过；Mock 评测执行／结果／意图／语义与安全均通过；`/api/v1/catalog` 保持原响应结构并返回 6 个指标、3 个模板，Schema 外键来自演示数据库。
- Phase 20 验证（2026-10-15）：836 项 pytest、Ruff、Python 编译、`git diff --check` 通过；Schema 缓存、手动刷新接口及启动扫描测试通过；Mock 执行／结果／意图／语义 200/200、澄清 8/8、安全 420/420。
- Phase 21 验证（2026-10-16）：839 项 pytest 通过（1 条既有 Starlette/httpx 弃用提示），Ruff、Python 编译与 Mock 评测通过；新增迁移后刷新脚本的 HTTP 请求、URL 校验和多实例失败处理测试通过。Mock 评测只验证本地固定题集，不代表模型准确率。
- Phase 22 验证（2026-10-16）：841 项 pytest 通过（1 条既有 Starlette/httpx 弃用提示），Ruff、Python 编译、`git diff --check` 和 Mock 评测通过；新增逐条主张/证据复核、只过滤未通过建议、漏审即降级测试。复核模型仍可能判断错误，Mock 只验证流程。
- README 补充 Schema 提示词说明（2026-10-16）：记录缓存 Schema 经 `_schema_prompt()` 转为表、字段、主键和外键文本，再作为 `Schema:` 上下文发送给模型；`git diff --check` 通过。
- README 补充 `QueryPlan` 说明（2026-10-16）：增加单条查询的对象结构示例，并说明 `queries` 保存分析项、顶层字段兼容读取且计划对象不执行 SQL；`git diff --check` 通过。
- README 补充建议二次复核边界（2026-10-16）：说明复核多一次模型请求、沿用相同模型配置、不依赖 Ragas，且模型判断仍可能出错；`git diff --check` 通过。
- Phase 23 验证（2026-10-16）：841 项 pytest 通过（1 条既有 Starlette/httpx 弃用提示），Ruff、Python 编译、内联 JavaScript 语法、`git diff --check` 和 Mock 评测通过；新增空描述保存后返回全部查询结果的 API 回归。
- Phase 24 验证（2026-10-16）：842 项 pytest 通过（1 条既有 Starlette/httpx 弃用提示），Ruff、Python 编译、内联 JavaScript 语法、`git diff --check` 和 Mock 评测通过；新增运行时不重复语义校验、输出字段变化时要求重新保存的回归。
- Phase 25 验证（2026-10-16）：845 项 pytest 通过（1 条既有 Starlette/httpx 弃用提示），Ruff、Python 编译、`git diff --check` 和 Mock 评测通过；覆盖 Schema TTL 到期重扫、引用列类型变化拦截与历史视图兼容。Mock 通过 208 项，只验证固定评测管线。
- Phase 25 数据回填（2026-10-16）：经用户授权，为 `data/saved_views.json` 中 4 个历史视图补充当前源表 Schema 签名；回读核对视图数量、ID 和签名外字段均未变化。
- Phase 25 本地接口验证（2026-10-16）：`/health` 返回正常，4 个已保存视图均可列出并运行，状态码全部为 HTTP 200。
- Phase 26 验证（2026-10-16）：847 项 pytest 通过（1 条既有 Starlette/httpx 弃用提示），Ruff、Python 编译、内联 JavaScript 语法、`git diff --check` 和 Mock 评测通过；回归覆盖保存建议意图、普通视图不调用建议模型、建议视图基于最新筛选数据重生成、空结果降级和建议故障不影响数据查询。Mock 查询与 SQL 安全评测通过（200/200 查询、420/420 安全项），仅验证固定评测管线。
- Phase 27 验证（2026-10-16）：849 项 pytest 通过（1 条既有 Starlette/httpx 弃用提示），Ruff、Python 编译、内联 JavaScript 语法和 `git diff --check` 通过；新增页面 DSL 布局持久化、旧 DSL 兼容包装、非法绑定拒绝及自然语言筛选响应别名回归。Mock 查询与安全评测全部通过（200/200 查询、420/420 安全项），只验证固定评测管线。
- 文档补充（2026-10-16）：新增 `text2sql-use-cases.md`，说明 Text2SQL 的 BI 报表追问、企业数据问答和嵌入式自助分析三类场景，并标注本项目对应能力与当前缺口；`git diff --check` 通过。
- Phase 28 验证（2026-10-25）：856 项 pytest 通过；新增 Context 信任/预算、LangChain Gateway 规范化与错误分类、Tool Runtime 策略与只读 SQL 执行、Workflow 终态约束、HTTP Trace API 回归。Ruff、Python 编译与 Mock 评测按下方命令复核。
- Phase 29 功能冒烟（2026-10-29）：`scripts/evaluate_harness.py` 的只读单查询、澄清、危险 SQL 阻断 3/3 行为用例通过；新增供应商工厂/模型路由/结构化输出/Pydantic Schema/Tool 状态/Artifact/会话缓存/Schema 检索/Trace 持久化与运行控制面 API。按用户要求先实现功能，完整回归暂缓。
- Phase 30 迁移验证（2026-10-29）：MySQL 8.4 迁移完成，业务库 customers=3、orders=4；状态库 query_history=464、conversation_turns=980；源/目标行数一致。应用 `/health`、`/api/v1/schema`、`/api/v1/history`、4 个保存视图运行均返回 HTTP 200。
- Phase 31 清理验证（2026-10-29）：`data/` 下仅保留 `saved_views.json`，SQLite 数据库与迁移/初始化脚本已移除；MySQL 8.4 中 customers=3、orders=4、query_history=464、conversation_turns=980。860 项 pytest 通过，Mock 问数与 SQL 安全评测退出码 0，Harness 行为评测 3/3 通过；Ruff、编译和 diff 检查通过。
- Phase 32 目录验证（2026-10-30）：865 项 pytest 通过；Harness 依赖方向、领域层反向依赖、Harness 无业务专用扁平模块、旧 alias 指向 canonical 模块均有自动测试；MySQL 数据与保存视图运行不受影响。
