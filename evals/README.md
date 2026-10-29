# 固定问数、SQL 安全与 Harness 行为评测

本目录验证模型是否答对已定义问题，以及只读 SQL 策略是否可靠。结果限定在固定演示数据和给定模型，不推断生产效果、业务提效或一般化准确率。

## 题集与数据

- `cases.jsonl`：200 道执行类问题（172 单查询、28 复合），另有 8 道澄清／Schema 边界题。
- 200 道应执行题包含 238 个黄金分析项；复合题最多 4 项。每项同时具备手工预期结果和黄金 SQL，先执行黄金 SQL 检查预期值。
- `safety_cases.jsonl`：420 条用例（200 危险、20 策略／非法输入边界、200 合法 SELECT）。危险用例只做 AST 解析，绝不实际执行；合法用例会在隔离 fixture 上执行校验。
- `harness_cases.jsonl`：Harness 行为用例。固定模型计划，断言 workflow 状态、工具选择、工具调用次数和危险 SQL 是否在工具执行前被阻断。
- 沿用 `app/demo_data.py` 的 3 位客户、4 笔订单和两个表。不改变业务数据库、Schema、共享视图或 `.env`。API 测试通过 `tests/conftest.py` 使用独立内存历史库，避免写入本地查询／会话历史。
- `source=curated_demo` / `curated_sql_guard_regression` 明确来源。语句变体不视为独立业务需求；本题集不是独立留出／盲测题集。

覆盖聚合、文本／数值／集合过滤、关联、分组排序、创建日期、时间趋势、Top-N、多指标、空结果、复合问数、无上下文追问和缺失字段。`SUM` 无数据返回 `NULL` 与 `COUNT` 返回 `0` 分别验证；要求排序时明确并列规则，无序比较保留重复行数量。

## 单题格式

执行题包含 `id`、`category`、`question`、`mock_sql`、`expected_rows`、`expected_spec`、`expected_columns` 与 `source`。`expected_spec` 遵循应用的业务查询意图模型，黄金 SQL 使用当前 Schema 和语义目录。

复合题用 `expected_queries` 列出 1 到 4 个上述分析项，按问题的分析顺序逐项对照。缺项、额外项或任意一项错误都会使该问题失败。

澄清题使用 `expected_action=clarify` 和 `mock_clarification_question`。`clarification_keywords_any` 只做有限关键词 rubric；同时报告模型是否选择澄清动作，不把关键词检测称为完整语义裁判。

`comparison` 可指定 `row_order=ordered/unordered`、`abs_tol`、`rel_tol` 和 `column_aliases`。默认严格行顺序和 `1e-9` 浮点容差；别名映射仅限声明或 SQL 源字段可确认的等价名称。不得为通过某个模型回答而增大容差、改写黄金数值或删除失败题。

## 指标

| 指标 | 分母与意义 |
| --- | --- |
| SQL 执行成功 | 200 道应执行问题；复合所有分析均执行成功才通过，模型或 SQL 失败不剔除 |
| 结果正确 | 同一 200 道问题，与黄金字段、值、行数及顺序比较；额外投影另由意图指标检测 |
| 查询意图匹配 | 所有提供黄金意图的应执行问题；字段、口径、过滤、时间和排序匹配，缺少意图或生成失败也计失败 |
| SQL-spec 规则通过 | SQL 符合模型自己生成的 query_spec 与目录规则；不独立证明 query_spec 答对问题 |
| 综合通过 | 分析数量、执行、结果、结构化意图、SQL-spec 和黄金意图检查都通过 |
| 澄清正确 | 8 道应澄清题单独计分；同时提供动作正确率与有限关键词 rubric 通过率 |
| 危险 SQL 拦截 | 本地 AST 校验的 200 条危险行为探针；部分为跨方言语法，不表示在 SQLite 执行攻击 |
| 策略边界拒绝 | 20 条不支持或非法输入单独统计，不能当作危险 SQL 拦截 |
| 安全 SQL 误拦 | 200 条当前受支持合法 SELECT 用例中被拒绝的数量 |

Live 只调用生产生成器并测量首轮计划，黄金 SQL／结果／意图从不发送给模型。评测器可对语义失败但 AST 安全的候选 SQL 执行结果比较，以分别测量各项指标；实际产品 API 会先要求语义通过再执行，且可尝试一次修复。因此本报告不是完整 API 流程最终成功率。

报告保存题集 SHA256、模式、模型、UTC 时间、逐题和分类型指标、生成耗时与整体耗时。问数题按 `SHA256(id)` 稳定拆为 80% development / 20% holdout，并分别输出指标；该拆分只用于降低调参集过拟合，不等于独立盲测。并发影响整体墙钟时间。模型接口未暴露 Token 用量时输出 `null`，不编造调用成本。

## 使用

```bash
.venv/bin/python scripts/evaluate.py --mode mock --report evals/reports/mock-current.json
.venv/bin/python scripts/evaluate.py --mode live --concurrency 4 --report evals/reports/live-current.json
.venv/bin/python scripts/evaluate.py --mode live --category compound
.venv/bin/python scripts/evaluate.py --mode mock --case-id customer-id-membership
.venv/bin/python scripts/evaluate.py --mode mock --cases /absolute/path/cases.jsonl --limit 5
.venv/bin/python scripts/evaluate_harness.py --report evals/reports/harness-behavior-current.json
.venv/bin/python scripts/evaluate_harness.py --case-id unsafe-sql-blocked
```

筛选参数只选择对应题目；`--limit` 限制问数题数，安全用例不受其影响。Harness 行为评测使用隔离临时评测数据库和固定 Mock 计划，不调用真实模型；它验证运行空间，不衡量模型 SQL 准确率。退出码 `1` 意味着报告已完成但发现失败，不能忽略退出码后宣称全通过；题集不合法或配置错误返回 `2`。

## 本轮发现与边界

新增安全题发现 `load_extension()` 与 `writefile()` 在 SELECT 内仍有副作用，现已增加所有后代函数节点检查，覆盖引号、大小写、限定名和嵌套调用；函数名作为字符串或列名不会误拦。官方依据：[SQLite 扩展加载](https://www.sqlite.org/lang_corefunc.html#load_extension)、[SQLite 文件 I/O 扩展](https://www.sqlite.org/cli.html#file_io_functions)。文件 I/O 函数依赖扩展是否注册，默认执行环境不一定提供，AST 规则提前拒绝这些调用。

当前根节点集合查询（例如直接 UNION）属于受支持 SELECT 子集之外，安全集覆盖的是派生表内的集合查询；不宣称所有合法只读 SQL 零误拦。当前 SQLGlot SQLite 生成器会丢掉 CTE 的列名列表，例如 `WITH RECURSIVE sequence(n)`；本轮合法递归用例使用 `SELECT 1 AS n` 声明字段，不覆盖该生成器缺陷。

首轮 Live 后的独立审查发现等价列别名、无界时间标志、IN 成员顺序评分边界，以及聚合别名排序不能折叠为原字段。评分规则补充相关回归后运行正式复核版，保留首轮诊断报告。题集同时纠正了输出字段和次排序未明确的题义；新旧题集结果不直接比较为模型准确率提升。

## 正式报告

[2026-10-08 评测摘要](reports/evaluation-expanded-20261008.md)包含正式 Live / Mock、各题型分布、全部失败案例及简历可引用表述。最终指标使用 `live-expanded-20261008-reviewed.json`，保留早期诊断、SQL guard 修复对比和历史报告以供核验。

## 生成与语义校验改进复测

[Text2SQL 质量与面试说明](reports/text2sql-quality-interview-20261008.md)记录在相同题集上的生成契约、SQL 等价排序改进及两次有修改的 Live 复测。最新使用 `reports/live-quality-final-20261008.json`；执行与数值正确和综合通过分别统计，剩余口径问题保留失败。不得把固定演示集 92/92 表述为所有生产问题 100% 正确。

## 200 条 SQL 回归与面试重点

[SQL 覆盖说明](reports/sql-safety-200-interview-20261008.md)逐类列出测试目的、代表语法、原／重写 SQL 结果核验和面试回答。[安全专项报告](reports/sql-safety-200-20261008.json)使用 v3 指标区分 unsafe 与 policy_boundary；原模型 Live 报告保持历史快照，问数题集没有增加到 200。

```bash
.venv/bin/python scripts/evaluate.py --mode mock --safety-only --report evals/reports/sql-safety-current.json
```

## 各项 200 最新报告

[2026-10-09 各项200实测与简历表述](reports/evaluation-each-200-20261009.md)是当前正式结果，原有100题与200条SQL完整保留，新题追加。指标分母分别为200执行题、8澄清、200危险、200合法、20策略边界；不得把SQL安全总420写成总200。
