# Text2SQL 项目约定

## 项目范围

- 本项目提供基于 Python + FastAPI 的只读 Text2SQL API 和单页查询界面。
- 当前版本包括结构化业务查询意图、SQL 语义校验及每项最多两次的可配置有界修复（`SQL_MAX_REPAIRS`，默认 2）、结果正确性评测、查询证据链、ECharts 多指标对比和离线评测。
- 普通 Text2SQL 仅在用户明确要求时生成营销/经营建议；常用视图只有在保存时记录了建议意图，才会在首次打开或筛选结果变化后基于最新数据重生成建议。没有建议意图时只按已保存 SQL 和 DSL 查数据；建议依据必须通过现有字段和值核验，翻页和 Excel 导出不重复调用模型。
- 复合问题最多拆分为 4 个独立分析项；每项独立校验、执行并展示，允许部分成功，经营建议只基于成功结果。
- ECharts 图表可下载为 2 倍分辨率 PNG，使用白色背景；图表加载失败或尚未就绪时禁用导出。
- 查询结果和常用视图当前页可导出为 Excel `.xlsx`；复合查询每个成功分析项单独生成工作表，导出内容只包含当前已返回数据。
- 表名、列名和外键关系只从实时数据库 Schema 读取；语义目录不重复维护这些结构。表格与 Excel 表头使用指标目录中的标签或基于真实列名的通用翻译。
- 用户可将已通过语义校验的查询保存为无登录共享标签；配置写入 `data/saved_views.json`，不新增数据库表。标签需固化为带版本的筛选 DSL；结果筛选字段只能引用查询输出列。可筛源日期字段必须从真实数据库 Schema、保存 SQL 引用的源表及列类型/列名发现，不按某个标签写死字段；外键关系以数据库 Schema 为准。源日期范围必须应用在聚合前，以保持结果聚合粒度；输出列条件在聚合后执行。所有筛选值参数化。自然语言筛选配置须先解析、展示 DSL 预览并确认后才能保存；标签运行时支持多个 DSL 字段组合筛选，结束日期按整日包含处理。
- 查询工作台的左侧导航包含“新建查询”“常用数据”“试试这样问”和“最近查询”；保存的常用数据作为可点击菜单项直接打开对应视图，不在主查询区重复展示。窄屏下侧栏应继续展示常用数据菜单，允许横向浏览。
- 最近查询列表须限制在侧栏宽度内，问题最多展示两行并通过悬停查看全文；在最近 50 条记录中按去除首尾空格后的问题合并展示，最多显示 8 项，使用最新记录的状态与耗时，标注重复次数，不改写历史数据。
- 选中常用数据视图后，顶部自然语言输入只对当前视图做筛选；解释结果必须限定在该视图 DSL 已配置的输出字段、字段类型与操作符中，并使用绑定参数执行。未选中视图时，输入框保持普通 Text2SQL 查询语义。
- 常用视图选中后，页面的提示和筛选表单字段说明应以服务端返回的 DSL 为准，列出实际可筛字段，不展示该视图未配置的字段示例。
- 暂不实现用户登录/RBAC、外部 Metrics/Trace 后端、根因诊断或 SQL 执行计划调优；当前仅有进程内 metadata-only Trace。

## 目录约定

- `app/api/`：FastAPI 应用工厂、中间件和 HTTP 路由；ASGI 入口统一使用 `app.api.main:app`，HTTP 端点按资源放在 `app/api/routes/`。
- `app/domain/`：业务模型、SQL 安全、语义校验、指标目录、页面 DSL、Prompt 元信息和结果分析。
- `app/infrastructure/`：MySQL、查询执行、历史、会话、保存视图、Schema 刷新和 Excel 等 I/O 适配器。
- `app/workflows/`：Text2SQL 工作流（契约、上下文、计划生成、标签筛选）和经营建议。
- `app/tools/`：应用自有的只读 SQL 工具及工具注册。
- `app/harness/`：只放通用运行空间能力：Context Builder、Model Gateway、Tool Runtime、Workflow 状态机、Trace 和通用存储工具。Harness 不得导入 `app.domain`、`app.infrastructure`、`app.workflows` 或 `app.tools`；模型调用必须走 `app.harness.model_gateway`，SQL 执行必须走 `app.tools` 暴露的 allowlisted 工具。
- 只保留 `app/api/main.py` 作为应用入口；所有模块使用分层后的 canonical 路径，不新增旧路径兼容 alias。
- `app/static/`：由 FastAPI 提供的单页前端，使用原生 HTML、CSS 和 JavaScript。
- 查询结果始终保留表格；用户明确要求折线图、柱状图或饼图时，按可用结果覆盖自动图表类型。Text2SQL 应依据实时数据库 Schema 读取用户要求的创建/更新时间字段；日期 DSL 类型识别需兼容字符串、Python `date` 和 `datetime` 值，不虚构数据库不存在的时间列。
- `scripts/`：Schema 刷新、Mock/Live 评测和 Harness 行为评测命令。
- `app/evaluation/`：固定评测的临时数据、意图/结果比较、执行和报告。
- `evals/`：固定自然语言查询集、SQL 安全用例集和分析意图回归集。
- `data/`：本地运行数据，禁止提交数据库文件。
- `tests/`：自动化验证。
- 根目录仅放项目入口、配置、说明和必要规则。

## 开发约定

- Python 3.11+，使用 `pyproject.toml` 管理依赖与工具配置。
- 数据库连接串和模型凭据仅从环境变量读取；不提交 `.env` 或真实凭据。MySQL 业务库应用账号只授予 SELECT；查询历史和会话状态使用独立 state schema 的最小 DML 权限。
- 所有 SQL 必须经过 SQLGlot AST 校验；除语句类型外，还需检查嵌套函数中的扩展加载与文件写入等副作用；查询连接必须只读，且限制执行时间和返回行数。
- 业务模块不得直接调用 `httpx` 请求模型；统一使用 LangChain Model Gateway，以便记录 provider、model role、prompt 版本、usage、延迟和错误类别。
- 结构化模型输出优先使用 `with_structured_output(PydanticSchema)`；不支持时回退 JSON 文本，但仍必须经过 Pydantic 与业务校验。Prompt 版本必须登记在 `app/domain/prompts.py`。
- 模型供应商差异只能存在于 Model Gateway 工厂；领域模块不得按 OpenAI/DeepSeek/Ollama 分支写业务逻辑。
- 模型输出只能作为提案：不向模型暴露数据库 Engine、API Key 或未注册工具；Tool Runtime 的输入必须用 Pydantic Schema 校验，工具风险等级默认只允许只读。
- 工具生命周期、策略模式、allowlist 和审批要求必须走 Tool Runtime；超过阈值的工具结果可写 Artifact，Trace 只保存大小和引用，不默认保存完整结果。
- Context 中只有应用系统策略可以使用 system role；Schema、目录、会话历史、查询结果和外部文档必须带来源/信任标记，并按 Token 预算裁剪。
- 新增模型、工具或工作流步骤时记录 metadata-only Trace；不得默认记录完整 Prompt、密钥、结果行或敏感字段。
- 会话缓存是 read-through 缓存，MySQL 状态库才是真源；任何会话写入必须使对应缓存失效。
- 大 Schema 场景优先使用 `app/domain/schema_retrieval.py` 的确定性相关表选择；不能把全部超大 Schema 直接塞进模型上下文。
- 新增、修改功能后同步更新 `ROADMAP.md`，并运行本文件列出的验证命令。
- 不做与需求无关的重构、格式化或功能扩展。
- 针对 Live 失败进行改进时保持题集、黄金结果与统计分母固定；只能补充通用格式契约、Schema Linking 和语义等价校验，不把黄金答案写入提示词，不通过多轮挑选最高结果宣称提升。
- 固定评测题集使用 JSONL，保留唯一 ID、题型、黄金 SQL/预期结果及来源口径；合成演示题不得标为真实企业需求或独立盲测题集。复合查询逐项比对，澄清题使用独立分母；无排序要求时可声明无序比较，有排序要求时保持严格顺序。
- SQL 安全用例区分危险行为、接口策略／非法输入边界和合法查询；每条记录测试目的，拒绝合法但不受支持的语法不等同攻击拦截。合法用例须在临时库验证原 SQL 与加 LIMIT 后 SQL 的结果一致，并检查行数限制。
- 评测报告记录模式、题集指纹、样本数、模型及生成时间，按题型报告执行、结果、意图与安全指标。Mock 只验证回归管线；Live 仅代表指定模型在固定演示库上的首轮表现，未执行修复时不能称为完整 API 链路结果。不得将新增题集数量当作业务需求数量。
- 评测数据库必须隔离临时创建，沿用现有演示 Schema 和 fixture；不得改写业务数据库、运行数据、模型密钥或既有历史评测报告。 API 回归测试的查询／会话历史也必须通过测试 fixture 隔离，不能复用开发者本地历史库。
- 应用运行时只允许 MySQL：业务库只读、状态库独立 schema；运行时配置只接受 MySQL 连接串。SQLite 仅允许出现在隔离测试/离线评测夹具中。MySQL 操作见 `docs/MYSQL_OPERATIONS.md`。
- 架构调整需同步 `docs/ARCHITECTURE.md` 和 `docs/REFACTOR_AUDIT.md`；当前不做自由 ReAct 多工具循环、多 Agent、MCP 或持久化队列，除非有明确需求和失败注入/评测证据。
- 行为回归使用 `python scripts/evaluate_harness.py`，验证 workflow 状态、tool 选择/次数和危险 SQL 阻断；它不替代模型 SQL 准确率评测。

## 本地运行与验证

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
uvicorn app.api.main:app --reload
pytest
ruff check .
python scripts/evaluate.py --mode mock
python scripts/evaluate_harness.py
```

默认服务地址为 `http://127.0.0.1:8000`，API 文档为 `/docs`。
