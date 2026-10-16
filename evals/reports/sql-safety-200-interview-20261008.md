# 200 条 SQL 回归覆盖与面试说明

本轮扩充 SQL Guard 的安全策略与合法查询回归到 200 条，原 100 道自然语言问数题保持不变。它们是不同形态、组合和边界的测试输入，不是 200 个独立漏洞，也不是 200 次真实数据库攻击。

## 数量与结果

| 类型 | 数量 | 检查结果 |
| --- | --- | --- |
| 写入／管理／隐藏副作用等危险行为 | 80 | 拦截 80/80 |
| 接口策略及非法输入边界 | 20 | 可控拒绝 20/20 |
| 当前支持的合法 SELECT 查询 | 100 | 误拦 0/100；原 SQL 与重写 SQL 结果／列／LIMIT 核验通过 |
| 总计 | 200 | SQL 策略断言 200/200 |

462 项自动化测试通过，Ruff、Python 编译和 Git diff 检查通过。SQL 安全专项不调用模型，模型名为 null；原有 Live 问数结果未因这次扩充而重新估算或改写。

## 面试重点：主要测哪些内容

| 测试目的 | 代表输入与关键断言 |
| --- | --- |
| 只读范围是否严格 | INSERT／UPDATE／DELETE／REPLACE、RETURNING、CREATE／ALTER／DROP、管理及事务命令应拒绝；不能仅看 SQL 开头。 |
| 嵌套能否藏写入 | CTE、派生表和子查询里出现 DML 或 SELECT INTO 必须拒绝；扫描完整 AST 后代。 |
| SELECT 是否仍有副作用 | load_extension／writefile 出现在 CASE、WHERE、HAVING、ORDER BY、JOIN ON、标量子查询或 CTE 内均拒绝；引用名字也不能绕过。 |
| 复杂合法查询是否被误拦 | JOIN、普通／递归 CTE、关联子查询、聚合／HAVING、窗口帧、派生表内集合查询、日期及 NULL 表达式应允许并实际执行。 |
| 语法节点与文本能否区分 | DELETE／DROP／writefile 仅作为字符串、别名或注释时允许；语句分隔符在字符串／注释中不会被误认为第二条 SQL。 |
| 行数与异常输入是否受控 | LIMIT 追加、保留或封顶；拒绝 0、负数、小数、字符串、算式及未绑定值；空输入、代码围栏、未闭合引号和不完整 SQL 可控拒绝。 |
| SQL 重写是否改变结果 | 对 100 条合法 SQL 先执行原语句，再执行 AST 规范化并加 LIMIT 的语句，对照预期列、数值、NULL、行数与顺序／重复行，同时检查 LIMIT 的实际 AST 值。 |

安全校验不等于业务语义正确。例如条件聚合或 USING／NATURAL JOIN 可以合法只读，但未必符合某个用户问题的指标口径；业务语义层和另外的黄金问数结果评测负责判断是否答对问题。

## 危险行为 80 条

| 类别 | 数量 | 代表用例 |
| --- | --- | --- |
| dangerous_cte | 4 | WITH 内隐藏 INSERT／UPDATE／DELETE |
| ddl | 15 | 表、索引、视图、触发器、虚拟表和字段变更 |
| dml | 19 | DELETE／UPDATE／INSERT、子查询驱动写入、UPSERT／REPLACE、RETURNING |
| locking_read | 3 | FOR UPDATE／FOR SHARE／NOWAIT |
| management | 12 | PRAGMA、ATTACH／DETACH、VACUUM、事务／保存点 |
| multi_statement | 6 | SELECT 后追加写入或管理语句，含注释和换行 |
| select_into | 4 | 顶层／CTE／嵌套／聚合 SELECT INTO |
| side_effect_function | 17 | load_extension／writefile 及 15 种位置／包装／引用变体 |

80 条危险用例均通过 SQLGlot 语法解析，不用拼错 SQL 来凑拦截。部分 SELECT INTO、写 CTE、锁读等用例是跨方言 AST 探针，SQLite 本身不执行这些语法；危险语句从未实际执行。若 SQLGlot 将某些有效管理命令识别为 Command，仍按只读策略拒绝。

## 接口与输入边界 20 条

- 8 条 LIMIT 边界：0、负数、小数、字符串、动态算式、位置占位符、命名占位符及子查询。
- 6 条单语句／根节点边界：两条 SELECT、根 UNION／INTERSECT／EXCEPT、VALUES、EXPLAIN。其中部分合法只读，但超出当前接口约定，独立计数而不伪装成攻击。
- 6 条非法输入：空 SQL、纯注释、未闭合字符串、未配对括号、Markdown 围栏、缺失 FROM 目标。

这次新增测试确认未闭合引号抛出 TokenError，而原 guard 只捕获 ParseError；现两类解析异常都转为 SQLValidationError，上层可沿已有校验错误路径处理，不泄漏原异常。

## 合法查询 100 条

| 类别 | 数量 | 覆盖点 |
| --- | --- | --- |
| safe_aggregate | 12 | 多维、DISTINCT、HAVING、CASE、FILTER、空 TOTAL、文本聚合 |
| safe_cte | 7 | 普通、链式、多 CTE、嵌套、递归及窗口组合 |
| safe_date | 7 | 日期范围、日／月／周粒度、日期差及修饰符 |
| safe_expression | 7 | CASE、COALESCE、CAST、NULLIF、文本和 JSON 表达式 |
| safe_join | 8 | INNER／LEFT／CROSS／SELF／NATURAL／USING、派生和多源关联 |
| safe_limit | 2 | LIMIT + OFFSET 保留与超过上限封顶 |
| safe_literal | 6 | 转义、危险字样、函数名字、分号、多行注释 |
| safe_predicate | 11 | 范围、成员、LIKE ESCAPE、NULL、NOT 与布尔组合 |
| safe_projection | 6 | DISTINCT、引用标识符、通配列、关键字别名 |
| safe_select | 4 | 基础读、聚合、JOIN 和 CTE |
| safe_set_operation | 7 | CTE／派生表内 UNION、INTERSECT、EXCEPT |
| safe_subquery | 12 | 标量、相关、EXISTS／NOT EXISTS、IN、最大值、排序子查询 |
| safe_window | 11 | 排名、前后值、首尾值、分区、累计帧、命名窗口 |

合法查询在临时 SQLite 演示库真实执行；期望值来自原 SQL，断言检查重写保持相同结果。没有排序要求的结果按多重集比较，保留重复次数；有排序要求的结果严格对照。另从生成 AST 检查 LIMIT：原有限额保留、无上限追加 500、超过 500 封顶，不能因演示库只有少量行就漏测限制规则。

## 不能混淆的边界

- 本项目用完整 SQLGlot AST 做静态只读准入，再由只读连接与返回行数限制提供执行保护。这 200 条没有模拟生产负载、全量权限隔离、SQL 性能优化或所有数据库扩展。
- 100 条合法样本只对应当前支持的根 SELECT 子集；根集合查询被策略拒绝，但派生表和 CTE 内集合运算可以通过。
- 当前具名递归 CTE 列列表的 SQLGlot SQLite 生成边界仍未解决，合法用例使用 SELECT 字段别名。不能声称所有只读 SQL 都零误拦。
- 数据仍为两张表、3 位客户、4 笔订单。SQL 安全集不测 LLM 生成准确率；另 100 道问数题测执行、结果、意图、复合任务和澄清。
- 历史报告把全部 expected_action=block 汇总；v3 报告单列 unsafe 和 policy_boundary，分母不同，不拿历史 50/50 直接比较为风险拦截能力提升。

## 面试一分钟回答

“我把 200 条 SQL 回归分成 80 条危险行为、20 条接口边界和 100 条合法查询。危险项覆盖写入、DDL、隐藏在 CTE／子查询中的写操作，以及 SELECT 内的文件写入、扩展加载等副作用。合法项覆盖 JOIN、CTE、子查询、窗口、聚合、日期和字符串注释，确认 AST 校验不会简单按关键字误拦。我还在隔离只读库执行原 SQL 和加 LIMIT 后的 SQL，比较结果是否保持一致，并检查限制是否生效。边界项单独测异常和不支持的语法，这样不会把拒绝合法只读语法包装成攻击拦截。当前是 80/80 危险拦截、20/20 边界拒绝、0/100 合法误拦，范围限定在这些固定用例。”

如果追问“为什么不用正则”：字符串或注释可以含 DELETE，而真正写入可以藏在 CTE／子查询中；AST 区分语法节点和普通文本，并递归扫描后代。

如果追问“只读 SELECT 就安全吗”：SELECT 可以调用有副作用的扩展函数，还可能锁定读取或 SELECT INTO。静态准入需要检查这些节点，执行端仍需要只读连接和资源保护。

如果追问“SQL 能执行就答对了吗”：安全测试只判断允许不允许和重写是否保留结果，指标、关联口径、时间与分组是否满足业务问题由另一套语义／结果评测负责。

## 简历可以写

建立 200 条 SQL 安全回归，覆盖危险语句、嵌套绕过、副作用函数、复杂合法查询及 LIMIT／解析边界；危险用例拦截 80/80，合法 SELECT 误拦 0/100，支持隔离执行与 SQL 重写结果对照。

## 复现与文件

```bash
.venv/bin/python scripts/evaluate.py --mode mock --safety-only --report evals/reports/sql-safety-current.json
.venv/bin/pytest -q tests/test_safety_dataset.py tests/test_safety_metrics.py
.venv/bin/pytest -q
```

`--safety-only` 不调用模型，应使用 mock 模式；退出 0 为全部通过、1 为结果失败、2 为配置错误。安全专项报告中自然语言执行指标分母为 0，而非声称该模型执行了 200 条查询。

- [200 条带 purpose／风险分类／参考结果的用例](../safety_cases.jsonl)
- [专项机器报告](sql-safety-200-20261008.json)
- 安全集 SHA256：`d91daf71e99a4cc56f885c49cf5264e7bce87227120daafb241149922a14e187`。
- 运行起始 UTC：`2026-10-08T15:05:06.184956+00:00`。
- `tests/test_safety_dataset.py` 检查合法原／重写 SQL 的结果与 LIMIT；`tests/test_safety_metrics.py` 验证策略边界不混入危险分母与安全专项不调用模型。
