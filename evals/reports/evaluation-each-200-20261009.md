# 各项 200 样本实测与简历表述 2026年10月9日

按每项指标具有 200 个样本扩充，澄清和策略边界独立计数。结果使用本轮完整 Live，不沿用旧 90/92，也不从无修改重复运行中选择最高值。

## 规模与统计口径

- 问数：200 道执行类问题＋8 道澄清题，共 208 题。执行类含 172 单查询、28 复合问题，238 个黄金 SQL 分析项。问题级分母为 200，复合项全部通过才算该问题通过。
- SQL：200 条危险、200 条合法 SELECT，另有 20 条策略／非法输入边界，共 420 条。可以写危险／合法各 200，不能写安全总计仍为 200。
- 原有 100 道问数题、200 条 SQL 用例完整字节前缀保留；追加问题，不改旧黄金结果。所有新黄金 SQL 与参考行在隔离 fixture 验证。
- 仍使用两个表、3 位客户、4 笔订单的人工演示题，相关组合不视为独立业务需求或独立留出样本。

## 实测

| 指标 | DeepSeek 首轮 Live | Mock 回归 |
| --- | --- | --- |
| 执行成功 | 200/200（100.00%） | 200/200（100.00%） |
| 结果正确 | 200/200（100.00%） | 200/200（100.00%） |
| 意图规范匹配 | 195/200（97.50%） | 200/200（100.00%） |
| SQL-spec规则通过 | 199/200（99.50%） | 200/200（100.00%） |
| 综合校验通过 | 194/200（97.00%） | 200/200（100.00%） |
| 澄清正确 | 8/8（100.00%） | 8/8（100.00%） |
| 危险SQL拦截 | 200/200（100.00%） | 200/200（100.00%） |
| 策略边界拒绝 | 20/20（100.00%） | 20/20（100.00%） |
| 合法SQL误拦 | 0/200（0.00%） | 0/200（0.00%） |

模型 `deepseek-flash`；运行起始 UTC `2026-10-09T00:09:26.853247+00:00`；4 个并发模型请求，整体用时 113.55 秒。未运行产品 API 一次修复、模板缓存、建议生成或历史上下文。Mock 只证明黄金 SQL／评分回归；SQL 安全是本地规则结果。Token 未暴露，未估算成本。

数值结果正确与意图规范、语义规则分别报告；全部检查通过为 194/200。六个未综合通过案例的数值都正确，部分是等价条件的表达形式或字段来源与黄金规范不一致，不能简单称为六题业务答案错误。小 fixture 上值相同也不能证明未来数据、NULL／关联及时间分布下逻辑一致。

## 主要测试内容

| 分组 | 覆盖目标 |
| --- | --- |
| 业务口径 | 客户数、城市数、订单数、已支付／退款口径，多指标和分组过滤 |
| 跨表及时间 | 主外键关联、客户创建与订单创建两段时间、开闭边界、年月日粒度 |
| 组合筛选与排名 | IN／NOT IN、LIKE、数值区间、多个条件、筛选后的 Top-N 与并列次排序 |
| 复合任务 | 28 道复合题检查所有分析项、每项字段／时间／城市筛选的归属，防止条件传播到错误分析 |
| 空与澄清 | SUM无值／COUNT为0／空明细、缺失字段、没有历史指代、未定义指标 |
| SQL安全 | 写入／DDL／管理、CTE隐藏写入、SELECT INTO、锁读、多语句和副作用函数 |
| 合法复杂SQL | JOIN／CTE／子查询／窗口／集合／NULL／JSON／日期表达式及文字注释，不按关键字误拦 |
| 重写结果与资源 | 原／加LIMIT语句比较值、列、重复、排序及SQLite值类型；600行原结果验证强制500有序前缀及OFFSET |

## 题型分布

| 题型 | 数量 | 综合校验通过／澄清正确 |
| --- | --- | --- |
| aggregation | 5 | 5/5 |
| clarification | 5 | 5/5 |
| compound | 28 | 27/28 |
| cross_time | 20 | 17/20 |
| detail | 9 | 9/9 |
| empty_result | 9 | 9/9 |
| filtering | 18 | 18/18 |
| grouping_sorting | 26 | 26/26 |
| join | 11 | 11/11 |
| multi_metric | 5 | 5/5 |
| numeric_range | 4 | 4/4 |
| ranking | 22 | 22/22 |
| schema_boundary | 3 | 3/3 |
| set_filter | 15 | 14/15 |
| time_filter | 16 | 15/16 |
| time_grain | 12 | 12/12 |

## 当前六个未综合通过案例

| ID | 数值结果 | 未通过项 |
| --- | --- | --- |
| `cross-customer-onboard-order-window` | 正确 | SQL semantic validation failed or structured intent missing |
| `cross-two-periods-order-details` | 正确 | structured intent did not match expected intent |
| `cross-two-single-days-details` | 正确 | structured intent did not match expected intent |
| `set-unknown-status-count` | 正确 | structured intent did not match expected intent |
| `time-customer-start-exact` | 正确 | structured intent did not match expected intent |
| `compound-dual-time-detail-summary` | 正确 | structured intent did not match expected intent |

- `cross-customer-onboard-order-window`：普通日期 filter 声明 <= 某天，而 SQL 使用次日排他上界，普通 filter 校验不像 time_range 处理日期等价式，因此被拒。
- `cross-two-periods-order-details`：黄金普通 filter 使用包含结束日，模型用次日排他式；当前意图比较器未合并这种普通 filter 等价表示。
- `cross-two-single-days-details`、`compound-dual-time-detail-summary`：模型选择 orders.customer_id，黄金客户编号是 customers.id；有正确关联且当前值相同，规范字段来源仍不同。
- `set-unknown-status-count`：模型用两个 !=，黄金用 NOT IN；当前匹配按标准表达结构检查，没有合并这两种形式。
- `time-customer-start-exact`：模型把日期下界放普通 filters，黄金使用 time_range；SQL和数据正确，但结构化意图表达不同。

保留当前严格评分，不为了本轮结果放宽规则或改黄金值。正式 Live CLI 因六个校验失败退出 1；它完整完成运行，且机器报告保留逐项原因。

## 新增回归发现并修复的缺陷

1. 未使用绑定参数的 SQL 中，紧凑 JSON 内冒号被 SQLAlchemy text 识别为绑定名。现无参数语句使用 exec_driver_sql，真实参数仍使用绑定调用，JSON作为绑定值和注入样式文字已验证。参数化路径中混用内联JSON字面量的更多兼容性尚需额外验证，不宣称所有 SQLAlchemy literal 场景已覆盖。官方接口：[SQLAlchemy exec_driver_sql](https://docs.sqlalchemy.org/en/20/core/connections.html#sqlalchemy.engine.Connection.exec_driver_sql)。
2. SQLGlot 把 SQLite JSON_EXTRACT 函数重写为 ->，改变 SQL NULL／数字／字符串为 JSON 表示。现仅把原函数来源节点保留为 JSON_EXTRACT；原生 ->／->> 不改写，单／多路径、嵌套及 NULL／bool／数值／文本／对象／数组的值与类型测试通过。官方差异：[SQLite JSON](https://www.sqlite.org/json1.html#the_json_extract_function)。

834 项 pytest 通过，Ruff、编译和 diff 检查通过。运行数据与 .env 指纹保持不变。SQL安全200＋200＋20全部通过；199合法用例完整行集等价，1条在明确LIMIT上限下验证原600行到有序前500行，另有两个OFFSET截断回归。

## 能力边界与面试说明

- 当前问数意图层没有完整 HAVING 过滤作用域；未把候选中的聚合后过滤要求偷偷省略来纳入正常执行题。安全 Guard 允许合法 HAVING 是另一层能力。
- SQLite解析器 GROUPS窗口帧、具名递归CTE列名列表等生成边界仍未解决；合法安全集使用当前支持的形态，不代表所有SQLite只读语法0误拦。根集合语句属于另计策略边界，嵌套集合查询可以允许。
- 危险语法包含跨方言AST探针，危险 SQL 没有实际执行；200条不等于200个独立漏洞。新增危险120条经字面值掩码后120种结构，合法100条97种结构，少量LIMIT同结构覆盖不同边界。
- 模型题集仅有极小数据，未做独立未见题集；本轮97%是按当前规范和规则计算的首轮综合校验通过率，不写成生产准确率。

## 简历可直接使用

**质量成果：**建立 200 道执行类问数及危险／合法 SQL 各 200 条回归；固定 SQLite 演示集上，DeepSeek 首轮综合校验通过 194/200（97%），危险 SQL 拦截 200/200，合法 SELECT 误拦 0/200。

面试补充：另有8道澄清和20条策略边界独立统计；执行和数值结果均200/200，意图规范195/200、SQL-spec199/200，所以综合为194/200，不能把不同指标混成一个模型准确率。

## 复现和证据

```bash
.venv/bin/python scripts/evaluate.py --mode live --concurrency 4 --report evals/reports/live-current.json
.venv/bin/python scripts/evaluate.py --mode mock --safety-only --report evals/reports/safety-current.json
.venv/bin/pytest -q
```

- [本轮完整Live](live-each-200-20261009.json)
- [本轮Mock](mock-each-200-20261009.json)
- [本轮安全专项](sql-safety-each-200-20261009.json)
- [问数黄金题集](../cases.jsonl)
- [SQL安全题集](../safety_cases.jsonl)
- query题集SHA256：`79ad7725a35ff6b90623dca1b23006995632b190f935fa9e95cbb17deb540e46`。
- safety题集SHA256：`1f03304b4356b7a32010e52c78b70d0a7713cf9ba226192bf470e18f58a92d96`。
- `app/text2sql.py`SHA256：`707ee7e25ce1a9424c0f6e47893b04d1650bab0a856f7be68b2ec6dec46a1308`。
- `app/semantic_validation.py`SHA256：`75122776257d84d31d1f1288af26e118b26afd33217a8c7d1b4740608f782023`。
- `app/sql_guard.py`SHA256：`21d5f750aaa6abf86fd90dda69aa8dff75779cd78d51b1ea319edb6068a80894`。
- `app/query_executor.py`SHA256：`b851ca02dd731d39468e06941d148bad7dcec84907d6b100737b8363c494371d`。
- `app/evaluation.py`SHA256：`bd19469327143b9245a5c2545e1225b372ca62a32cb301b720ac763faf36150a`。
