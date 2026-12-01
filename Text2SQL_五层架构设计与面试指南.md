# Text2SQL 智能问数与数据分析平台｜5+2 架构设计

> 项目定位：基于 LLM 的智能问数与数据分析 Agent，重点解决自然语言理解、业务指标映射、SQL 生成、安全执行及结果可信度问题。
>
> 设计原则：模型负责理解与规划，代码负责安全边界与确定性执行；按需拆分任务，不为架构复杂度而引入多 Agent、DAG 或开放式 ReAct。

## 1. 核心架构（优先记忆）

**数据治理 → 上下文构建 → Agent 编排 → SQL 安全执行 → 结果治理**

两大横向支撑体系：基础设施体系、评测与观测体系。

| 架构层 | 核心职责 | 核心产物 | 解决的问题 |
|---|---|---|---|
| 数据治理层 | 输入清洗、参数校验、非法输入治理 | 合法查询请求 | 输入是否合法？ |
| 上下文构建层 | 会话条件、Schema Linking、Semantic Layer、上下文治理 | Structured Context | 给 Agent 提供什么信息？ |
| Agent 编排层 | Router、Planner、QueryPlan、Workflow、容错 | QueryPlan、QuerySpec、SQL | 如何完成查询任务？ |
| SQL 安全执行层 | AST 校验、语义校验、Tool Runtime、只读执行 | ResultSet / Error | 如何安全、正确地执行 SQL？ |
| 结果治理层 | 结果校验、证据链、汇总、经营分析 | 最终回答、数据表格、图表 | 输出是否可信？ |

### 1.1 整体架构图

```mermaid
flowchart TD
    U[用户自然语言输入] --> A[01 数据治理层]
    A --> B[02 上下文构建层]
    B --> C[03 Agent 编排层]
    C --> D[04 SQL 安全执行层]
    D --> E[05 结果治理层]
    E --> F[最终回答与业务产物]
    D -->|可修复异常| C
    E -->|结果结构校验失败| C
    C -->|按需补充上下文| B
    S[基础设施体系] -.-> B
    S -.-> C
    S -.-> D
    O[评测与观测体系] -.-> A
    O -.-> C
    O -.-> E
```

说明：上述是逻辑主链路，不是所有请求都必须逐层执行一次。Agent 编排负责流程控制，可以按需调用上下文构建、SQL 执行和结果校验。高频模板查询可以提前匹配并跳过完整的 LLM 规划流程，但不能跳过安全与语义校验。

## 2. 五层架构详细职责

### 2.1 数据治理层（Data Governance）

**职责：** 保证进入系统的用户输入和请求参数合法。

- 输入清洗：空白字符、格式、编码、长度等检查。
- 请求参数校验：question、session_id、max_rows 等字段约束。
- 非法输入治理：识别明显不合法的请求；输入内容不得改变系统安全策略。
- 可信边界：用户输入始终作为数据处理，不允许覆盖系统指令或权限。

**输入：** 原始用户请求。

**输出：** 经过校验的查询请求，或明确的拒绝/错误信息。

**实现边界：** 当前仓库具备基础请求参数校验；完整的输入清洗、编码治理和专项输入安全策略是完善方向。输入过滤不能替代后续 SQL 安全控制。

### 2.2 上下文构建层（Context Engineering）

**职责：** 为 Planner 准备与当前问题相关、可信且符合 Token 预算的上下文。

| 模块 | 职责 |
|---|---|
| Session Context | 加载历史对话、已确认条件、历史查询摘要与结果样例 |
| Query Rewrite | 结合历史上下文补全指代和查询条件；独立改写模块属于演进能力 |
| Semantic Layer | 提供业务指标名称、别名、定义、计算表达式及必要过滤条件 |
| Schema Linking | 匹配相关表、字段及外键关系，为 SQL 生成提供结构依据 |
| Context Builder | 标记来源、信任级别和优先级，管理 Token 预算、历史摘要及上下文组装 |

```mermaid
flowchart TD
    Q[当前问题] --> S[会话加载与条件补全]
    S --> M[业务指标匹配]
    S --> R[相关 Schema 检索]
    M --> R
    R --> J[外键与关联关系上下文]
    S --> C[Context Builder]
    M --> C
    J --> C
    P[系统规则与 Prompt] --> C
    C --> T[优先级与 Token 预算治理]
    T --> X[结构化上下文]
    X --> L[LLM Planner]
```

**输入：** 用户问题、会话历史、数据库 Schema、指标目录、系统规则。

**输出：** 供模型使用的结构化消息与上下文来源清单。

**关键边界：** Semantic Layer 负责定义指标口径，Schema Linking 负责检索数据库结构，Context Builder 负责管理和组装信息。三者归入同一逻辑层，但实现职责保持独立。指标目录仍由底层知识模块维护。

**当前实现：** `semantic_catalog.yaml` 维护业务指标；`schema_retrieval.py` 使用关键词、指标目录和外键关系进行相关表选择，小库在预算内使用全量 Schema。外键补充受预算限制，并非完整的多跳 JOIN 路径搜索；向量混合检索与多跳关系补全不属于已确认的当前能力。

### 2.3 Agent 编排层（Agent Orchestration）

**职责：** 基于上下文进行结构化规划，并控制查询执行流程、异常反馈和任务汇总。

| 模块 | 职责 |
|---|---|
| Router | 高频模板匹配与 AI Planner 路由；独立业务意图路由可按需扩展 |
| Intent | 理解查询目标，关键条件存在歧义时进行澄清 |
| Planner | 按分析目标决定是否拆分子问题，生成结构化查询计划 |
| QueryPlan / QuerySpec | 约束 SQL、指标、维度、时间范围、过滤条件、排序和行数 |
| Workflow | 通过确定性状态机控制规划、执行、分析和终态流转 |
| Recovery | 错误分类、有限修复、失败隔离与部分成功处理 |

#### 子问题拆分原则

- 简单查询直接生成单项查询计划。
- 同粒度、兼容口径的多指标查询优先合并；如果 JOIN 基数、过滤条件等会导致错误聚合，则应分开或采用正确的预聚合策略。
- 多维度、不同时间粒度或独立分析目标按需拆分。
- 依赖上游结果的多步骤诊断任务，后续可通过 DAG 或有界重规划支持。

当前 Planner 可输出最多 4 个独立分析项，每项拥有自己的 SQL 和 QuerySpec。各项目前顺序执行，而非 DAG 并行调度。按需合并同粒度指标是推荐优化原则，不代表当前 Planner 已保证始终采用该策略。

#### 执行模式选择

| 场景 | 推荐模式 | 项目状态 |
|---|---|---|
| 高频固定查询 | Template | 已实现完全匹配的预设查询 |
| 普通自然语言问数 | 确定性 Workflow | 已实现 |
| 复合分析 | Plan-and-Execute 思路 | 已实现结构化规划与独立查询执行 |
| 有上下游依赖的复杂分析 | DAG | 按需扩展 |
| 开放式数据探索 | 有界 ReAct | 暂不引入 |

**输入：** 结构化上下文或经过验证的模板。

**输出：** QueryPlan、QuerySpec、SQL，或需要用户补充的澄清问题。

#### QueryPlan 示例

以下为逻辑示例，展示现有计划结构，不代表实际执行结果。

```json
{
  "action": "execute",
  "queries": [
    {
      "question": "按城市统计已支付营收",
      "sql": "SELECT customers.city, SUM(orders.amount) AS paid_revenue FROM orders JOIN customers ON orders.customer_id = customers.id WHERE orders.status = 'paid' GROUP BY customers.city",
      "query_spec": {
        "metrics": ["paid_revenue"],
        "dimensions": ["customers.city"],
        "time_range": null,
        "filters": [],
        "order_by": [],
        "limit": null
      }
    }
  ]
}
```

### 2.4 SQL 安全执行层（SQL Execution）

**职责：** 通过代码控制 SQL 校验、执行权限和资源上限，不允许模型绕过执行边界。

```mermaid
flowchart TD
    A[候选 SQL 与 QuerySpec] --> B{AST 安全校验}
    B -->|不通过| X[拒绝执行]
    B -->|通过| C{Schema 与业务语义校验}
    C -->|通过| D[Tool Runtime 参数与策略校验]
    D --> E[只读数据库执行]
    E --> F{结果结构校验}
    F -->|通过| G[返回结果与证据]
    C -->|可修复错误| R{剩余修复预算}
    E -->|可修复执行异常| R
    F -->|字段不符合预期| R
    R -->|有预算| H[保留原 QuerySpec 并重新生成 SQL]
    H --> B
    R -->|预算耗尽| X
```

- AST 安全校验：SQLGlot 解析 SQL，拒绝非允许的只读查询、写操作及其他危险结构。
- Schema 与 JOIN 校验：检查引用表、字段及关联关系。
- 业务语义校验：核对指标表达式、必要过滤条件、维度、时间范围、排序及行数等要求。
- Tool Runtime：工具白名单、参数校验及执行入口二次安全检查。
- 执行约束：数据库只读连接、超时、返回行数限制；生产环境应使用最小权限数据库账号。
- 有界修复：允许修复的错误反馈给 Agent 编排层，保留原 QuerySpec，重新生成后必须重新经过全部校验。

**输入：** SQL、QuerySpec、Schema 和业务指标目录。

**输出：** ResultSet 或分类错误。

**修复次数：** 当前代码每项 AI 查询最多修复 1 次；用户希望升级为最多 2 次，属于待实施方案。模板查询失败不自动修复；AST 安全检查失败直接拒绝。不能把目标次数写成已实现能力。

### 2.5 结果治理层（Result Governance）

**职责：** 校验、汇总并展示查询结果，使回答可追溯。

- 结果结构校验：检查返回字段是否满足 QuerySpec 中的指标和维度要求。
- 结果汇总：收集各子查询结果，保留失败项及错误信息，支持部分成功返回。
- Evidence Chain：保留实际 SQL、业务查询意图、指标定义、校验结果、结果摘要和截断状态。
- 经营建议：用户明确要求时才生成；建议引用实际查询结果，并经过字段和值检查以及模型复核。
- 结果展示：表格、ECharts 图表、Excel 导出、常用视图。

**输入：** 各查询的 ResultSet、QuerySpec、校验记录和错误信息。

**输出：** 最终回答、查询证据、结构化数据及可选经营建议。

注意：结果字段校验不等于证明所有数值正确；经营建议中的证据一致也不等于证明因果关系。数值准确性仍需结合黄金 SQL、业务样本及专项评测验证。

## 3. 两大横向支撑体系

### 3.1 基础设施体系

| 模块 | 职责 |
|---|---|
| Model Gateway | 通过 LangChain 统一模型访问、角色模型配置、结构化输出、超时与重试 |
| Session / History | MySQL 保存会话及查询历史，支撑多轮问数 |
| Workflow State | 显式状态迁移、终态控制及运行事件记录 |
| MySQL / Cache | 业务只读数据库、状态数据库、Schema 和会话缓存 |
| 指标目录 / 模板目录 | 维护业务指标口径和高频查询模板 |

Agent Harness 在当前项目中承担 Context Builder、Model Gateway、Tool Runtime、状态机及 Trace 等通用运行能力。它与五层业务架构是支撑关系，不需要额外增加一个串行的 Harness 层。

### 3.2 评测与观测体系

| 评测维度 | 核心含义 |
|---|---|
| SQL 执行成功率 | SQL 是否能够成功执行 |
| 结果准确率 | 返回数据是否与黄金 SQL 预期结果一致 |
| 查询意图匹配率 | 指标、维度、时间、筛选条件是否符合需求 |
| 综合通过率 | 执行、结果、意图及规则校验是否均满足要求 |
| 澄清正确性 | 信息不足时是否正确澄清 |
| 危险 SQL 拦截率 | 危险查询是否被拦截 |
| 合法 SQL 误拦率 | 合法查询是否被错误拒绝 |
| 运行观测 | Trace、模型与工具调用、耗时、Token 用量；成本按可用用量与价格数据估算 |

此前核查的 README 记录了固定演示集评测：200 道执行类题中执行及数值结果通过 200/200，综合通过 194/200；危险 SQL 拦截 200/200，合法 SQL 误拦 0/200。该评测属于小型固定数据集离线结果，不代表生产准确率，也不等同于完整在线流程的通过率。安全测试与模型准确率分开统计。

## 4. 完整请求链路示例

用户问题：**按城市统计已支付营收和订单量，并给出经营建议。**

| 阶段 | 数据流转 |
|---|---|
| 数据治理 | 校验请求及输入长度等基础约束 |
| 上下文构建 | 加载会话、匹配 paid_revenue 与订单量口径、找到 customers / orders 及外键关系 |
| Agent 编排 | 若订单量口径有歧义，先澄清；口径明确后生成 QueryPlan。兼容统计粒度的指标可合并，必要时拆分 |
| SQL 安全执行 | 检查 SQL AST、表字段、关联及业务口径，经 Tool Runtime 只读执行 |
| 结果治理 | 检查返回字段、汇总数据、生成图表与证据；按要求生成并复核经营建议 |

```mermaid
sequenceDiagram
    participant U as 用户
    participant G as 数据治理
    participant C as 上下文构建
    participant P as Agent 编排
    participant E as SQL 安全执行
    participant D as MySQL
    participant R as 结果治理
    U->>G: 自然语言查询
    G->>C: 合法请求
    C->>P: Schema、指标、历史与约束
    alt 查询条件存在歧义
        P-->>U: 澄清问题
    else 查询条件明确
        P->>E: QueryPlan、QuerySpec、SQL
        E->>E: 安全与语义校验
        E->>D: 只读 SQL
        D-->>E: 数据或错误
        E-->>P: 执行结果或错误
        opt 可修复异常且存在预算
            P->>C: 按需补充上下文
            C-->>P: 更新后的上下文
            P->>E: 修复后的 SQL 与原 QuerySpec
            E->>E: 重新执行校验
            E->>D: 只读查询
            D-->>E: 查询结果
            E-->>P: 执行结果
        end
        P->>R: 各分析项结果与证据
        R-->>U: 数据、图表与可选建议
    end
```

此图展示主链路及有限修复的逻辑关系；结果校验失败时同样可反馈编排层，但需遵守剩余修复预算。模板查询快速通道未在此示例展开。

## 5. 简历技术难点统一命名

统一采用 **「架构模块｜核心技术方案」** 格式。

| 所属架构层 | 简历标题 |
|---|---|
| 数据治理层 | 数据治理｜输入清洗与安全防护 |
| 上下文构建层 | 业务语义｜Schema Linking 与 Semantic Layer |
| 上下文构建层 | 上下文工程｜动态组装与 Token 治理 |
| Agent 编排层 | Agent 编排｜任务规划与容错执行 |
| SQL 安全执行层 | SQL 治理｜AST 校验与安全执行 |
| 结果治理层 | 结果治理｜结果验证与证据溯源 |
| 评测与观测体系 | 质量评测｜多维指标与回归验证 |

可直接使用的编排难点描述：

**Agent 编排｜任务规划与容错执行：** 采用结构化规划与确定性 Workflow，针对复杂分析问题按指标、维度及时间粒度按需拆分子查询，继承会话条件并对歧义参数进行澄清；各查询独立校验与有界修复，支持失败隔离及部分成功结果汇总，提升复杂查询的稳定性。

说明：简历可省略最多 4 项和具体修复次数，面试追问时再说明实际实现参数。数据治理标题及具体描述应与真实落地范围保持一致。

## 6. 面试介绍（直接复述）

我做的是一个基于 LLM 的智能问数与数据分析平台，主要解决业务人员查询数据依赖研发、统计口径不一致以及复杂查询效率低的问题。

整个系统主要分为五层：首先通过数据治理层对用户输入进行合法性校验；其次通过上下文构建层，结合 Schema Linking、Semantic Layer 和会话历史完成相关知识检索与动态上下文组装。

Agent 编排层采用结构化规划与确定性 Workflow 相结合的方式，实现查询路由、子问题拆分、SQL 生成及容错执行。

SQL 安全执行层通过 SQLGlot AST、业务语义校验和只读 Tool Runtime 保证查询安全；结果治理层负责结果验证、证据溯源、数据汇总及经营分析。

同时通过 Model Gateway、状态管理、Golden Dataset 和 Trace 等基础能力，保障系统的准确性、安全性、稳定性及可追溯性。

### 为什么不直接使用 ReAct？

Text2SQL 的主链路相对明确，使用结构化规划与确定性 Workflow 可以降低自由工具调用的不确定性。模型负责理解问题和生成计划，代码负责安全校验与执行；复杂复合查询按需拆分，有依赖的分析任务再考虑 DAG，而不是所有查询都进入自主循环。

## 7. 当前实现与演进方向

以下基于此前对 GitHub 仓库的代码及 README 核查，并非本次重新运行测试的结果。

| 能力 | 当前实现 | 后续优化 |
|---|---|---|
| 数据治理 | 基础请求参数校验 | 完整输入清洗、编码与安全治理 |
| Query Rewrite | Planner 结合历史理解问题 | 独立结构化查询改写 |
| Schema Linking | 关键词、指标目录、有限外键关系补充 | 按需引入混合检索、多跳 JOIN 路径补全 |
| Semantic Layer | YAML 指标目录 | 按业务需求增强指标治理与版本管理 |
| 查询路由 | 固定模板匹配与 AI Planner | 独立业务意图与复杂度路由 |
| 子问题拆分 | 单轮最多 4 个独立分析项 | 预算控制、按粒度合并及任务依赖 |
| Workflow | 确定性状态机、顺序执行 | 有实际依赖需求时引入 DAG |
| SQL 修复 | 每项最多 1 次 | 升级到最多 2 次并验证收益 |
| 安全执行 | SQLGlot、语义规则、只读工具 | 身份认证、RBAC、租户及字段级权限 |
| 状态管理 | 会话持久化、请求内 Workflow 状态 | 按长任务需要支持 Run 持久化与恢复 |
| 评测观测 | 固定评测集、Trace | 扩展真实业务样本及线上质量观测 |

### 源码定位

- [项目 README](https://github.com/monstereat/text2sql/blob/main/README.md)
- [Agent Harness 架构文档](https://github.com/monstereat/text2sql/blob/main/docs/ARCHITECTURE.md)
- [主查询执行流程](https://github.com/monstereat/text2sql/blob/main/app/api/main.py)
- [Query Planner](https://github.com/monstereat/text2sql/blob/main/app/workflows/text2sql.py)
- [Schema Retrieval](https://github.com/monstereat/text2sql/blob/main/app/domain/schema_retrieval.py)
- [Semantic Catalog](https://github.com/monstereat/text2sql/blob/main/semantic_catalog.yaml)
- [Context Builder](https://github.com/monstereat/text2sql/blob/main/app/harness/context/builder.py)
- [Workflow 状态机](https://github.com/monstereat/text2sql/blob/main/app/harness/workflow/state_machine.py)
- [Tool Runtime](https://github.com/monstereat/text2sql/blob/main/app/harness/tool_runtime/runtime.py)

---

## 8. 八二原则｜最终记忆

**数据治理 → 上下文构建 → Agent 编排 → SQL 安全执行 → 结果治理。**

基础设施与评测观测贯穿全链路。后续简历、面试、架构图及代码演进统一基于这五层，不再重复增加职责相近的层。
