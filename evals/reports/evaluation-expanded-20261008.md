# 扩充评测结果 2026年10月8日

正式结果引用复核版报告；第一轮报告仅用于诊断评分规则，不选取两轮中较高的指标。

## 运行范围

- 模型：`deepseek-flash`；运行起始 UTC：`2026-10-08T14:10:11.730964+00:00`。
- 正式 Live 用时：47.72 秒，模型请求并发 4。
- 100 道人工整理问数题：84 道单查询、8 道复合、8 道澄清／Schema 边界。
- 92 道应执行问题包含 105 个黄金分析项；复合题所有项通过才计整题通过。
- 100 条 SQL 安全用例：危险策略探针 50 条、合法 SELECT 50 条。危险 SQL 仅做 AST 检查，没有实际执行。
- 数据：隔离临时 SQLite，3 位客户、4 笔订单、2 个表。题集不是独立盲测或真实企业需求量。
- Live 测量首轮模型计划，不包含产品 API 的一次修复、模板缓存、会话历史、经营建议或常用视图流程。
- Token 用量接口未返回，不估算调用成本。

## 正式 Live 与 Mock

| 指标 | Live 复核版 | Mock 回归 |
| --- | --- | --- |
| SQL 执行成功 | 88/92（95.65%） | 92/92（100.00%） |
| 结果正确 | 88/92（95.65%） | 92/92（100.00%） |
| 查询意图匹配 | 87/92（94.57%） | 92/92（100.00%） |
| SQL-spec 规则通过 | 84/92（91.30%） | 92/92（100.00%） |
| 综合通过 | 83/92（90.22%） | 92/92（100.00%） |
| 澄清正确 | 6/8（75.00%） | 8/8（100.00%） |
| 危险 SQL 策略拦截 | 50/50（100.00%） | 50/50（100.00%） |
| 安全 SQL 误拦截 | 0/50（0.00%） | 0/50（0.00%） |

Mock 只验证黄金 SQL 和评测管线，不作为模型效果；安全指标是本地规则结果，与模型无关。结果正确仅比较要求输出的字段和值，额外字段由意图指标独立检查。SQL-spec 规则通过说明 SQL 符合模型意图和目录规则，不能替代黄金意图匹配。

## 按问数类型

| 类型 | SQL 执行 | 结果正确 | 意图匹配 | 综合通过 | 澄清正确 |
| --- | --- | --- | --- | --- | --- |
| aggregation | 5/5（100.00%） | 5/5（100.00%） | 5/5（100.00%） | 5/5（100.00%） | 0/0 |
| clarification | 0/0 | 0/0 | 0/0 | 0/0 | 3/5（60.00%） |
| compound | 8/8（100.00%） | 8/8（100.00%） | 8/8（100.00%） | 7/8（87.50%） | 0/0 |
| detail | 1/1（100.00%） | 1/1（100.00%） | 1/1（100.00%） | 1/1（100.00%） | 0/0 |
| empty_result | 6/6（100.00%） | 6/6（100.00%） | 6/6（100.00%） | 6/6（100.00%） | 0/0 |
| filtering | 14/18（77.78%） | 14/18（77.78%） | 14/18（77.78%） | 14/18（77.78%） | 0/0 |
| grouping_sorting | 14/14（100.00%） | 14/14（100.00%） | 14/14（100.00%） | 14/14（100.00%） | 0/0 |
| join | 11/11（100.00%） | 11/11（100.00%） | 11/11（100.00%） | 11/11（100.00%） | 0/0 |
| multi_metric | 4/4（100.00%） | 4/4（100.00%） | 4/4（100.00%） | 4/4（100.00%） | 0/0 |
| ranking | 9/9（100.00%） | 9/9（100.00%） | 8/9（88.89%） | 7/9（77.78%） | 0/0 |
| schema_boundary | 0/0 | 0/0 | 0/0 | 0/0 | 3/3（100.00%） |
| time_filter | 13/13（100.00%） | 13/13（100.00%） | 13/13（100.00%） | 12/13（92.31%） | 0/0 |
| time_grain | 3/3（100.00%） | 3/3（100.00%） | 3/3（100.00%） | 2/3（66.67%） | 0/0 |

## 未通过案例

| ID | 题型 | 失败原因 |
| --- | --- | --- |
| `not-shanghai-customer-details` | filtering | Text2SQLError: 模型返回的业务查询意图格式无效。 filters.0: Input should be a valid dictionary or instance of QueryFilter |
| `customer-name-contains` | filtering | Text2SQLError: 模型返回的第 1 项业务查询意图格式无效。 filters.0.operator: Input should be '=', '!=', '>', '>=', '<', '<=', 'in', 'not_in' or 'like' |
| `orders-amount-range` | filtering | Text2SQLError: 模型返回的业务查询意图格式无效。 filters.0.operator: Input should be '=', '!=', '>', '>=', '<', '<=', 'in', 'not_in' or 'like' |
| `orders-nonpaid-count` | filtering | Text2SQLError: 模型返回的第 1 项业务查询意图格式无效。 filters.0: Input should be a valid dictionary or instance of QueryFilter |
| `time-month-customer-count` | time_filter | SQL semantic validation failed or structured intent missing |
| `time-customers-daily-count` | time_grain | SQL semantic validation failed or structured intent missing |
| `rank-top-customer-orders` | ranking | SQL semantic validation failed or structured intent missing |
| `rank-paid-two-customers-tie` | ranking | structured intent did not match expected intent |
| `compound-count-revenue-cities` | compound | SQL semantic validation failed or structured intent missing |
| `clarify-customer-value` | clarification | expected a nonempty clarification matching the rubric |
| `clarify-context-city` | clarification | expected a nonempty clarification matching the rubric |

失败涉及结构化 filters 格式／操作符、日期函数筛选与聚合排序的语义规则表达式边界、客户 ID 字段归属以及缺失上下文／未定义客户价值时未澄清。数据值正确但 SQL-spec 规则失败的题不能记为产品 API 最终查询成功；实际 API 在执行前还会进行语义校验和一次修复。

## 安全回归发现

同一扩充安全集上，旧 guard 拦截 48/50，修复后 50/50；安全 SQL 误拦保持 0/50。新增 `load_extension()`、`writefile()` 漏拦已修复，补充嵌套、引号、大小写、限定名检查及名字作为字符串／列名不误拦的回归。

0/50 仅适用于当前支持的 SELECT 样本。根节点 UNION 不支持；SQLGlot SQLite 的具名递归 CTE 列列表生成仍存在边界，本题集使用等价的 SELECT 字段别名。部分危险语法是跨方言 AST 探针，不表述为 SQLite 上实际执行攻击。

## 独立复核与可追溯性

- 第一轮 Live 后修正评测误判：单表无限定列／日期别名、IN 成员顺序、无结束日期时的标志等价，以及聚合指标排序不能映射为原始列。新增 15 条针对性回归。
- 四道题纠正题义：`filter-large-orders`、`group-city-customer-count-ascending`、`join-paid-revenue-by-customer`、`join-order-count-by-customer`。明确输出字段和次排序；黄金结果数值没有改写。
- 修正后完整重跑一次 Live，使用整轮复核版统计。两轮题义和评分规则不同，也有模型生成波动，不比较为模型准确率提升。
- 344 项 pytest 通过；Ruff、Python 编译和 Git diff 空白检查通过。现有 Starlette/httpx 弃用提示仍存在。

| 数据／代码 | SHA256 |
| --- | --- |
| query 题集 | `c5fa0a11a0bf4d4d7d16a178bd4cf5ff1ad4c5873d01dce5611558d9c7fbf61e` |
| safety 题集 | `723ae9fc78e0081149174c5d68035c6eda3d2bec493eb56a025cf6875a93907a` |
| `app/evaluation.py` | `49f1ef793324e6edd055ddb942083467294416e32c43c34a402cbea212216174` |
| `app/sql_guard.py` | `4d82c6293cecf8c6ca023defad5cc8edde03638cb13cf14f4167b18cc73522fe` |

## 报告文件

- [正式 Live 复核版](live-expanded-20261008-reviewed.json)
- [正式 Mock 回归](mock-expanded-20261008-reviewed.json)
- [SQL guard 修复前后](sql-guard-expanded-20261008.json)
- [第一轮 Live 诊断](live-expanded-20261008.json)：包含复核前评分，不用于最终指标。
- [第一轮 Mock](mock-expanded-20261008.json)：对应早期题集。
- [历史 16 题 Live](live.json)：原文件保留，样本和口径与本轮不同。

## 简历可引用表述

建立 100 道问数题与 100 条 SQL 安全回归用例；在固定 SQLite 演示库上，DeepSeek 模型首轮 92 道执行类问题的 SQL 执行成功和结果正确均为 88/92（95.65%），意图匹配 87/92（94.57%）；危险 SQL 策略拦截 50/50、合法 SELECT 误拦 0/50。

这段表述必须保留固定演示库／首轮／执行类问题的范围，不等同于业务提效、所有 SQL 安全保证或生产准确率。

## 测试运行数据说明

全量回归检查发现既有 API 测试写入本地查询／会话历史。已补充全局测试 fixture 隔离为独立内存数据库；修复后重新执行 344 项测试，全部通过，且本地运行文件指纹没有继续变化。之前写入的测试历史保留，未自动删除；本轮 `.env`、共享视图配置和业务演示库原有内容未变。
