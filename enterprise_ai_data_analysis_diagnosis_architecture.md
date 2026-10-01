# 企业 AI 数据分析与智能诊断平台
## 核心功能与架构设计

> 目标：将公司内部的**运营数据、业务数据、监控数据、日志、Trace、发布记录**统一接入 AI Agent，使员工可以通过自然语言完成数据查询、趋势分析、异常定位和根因诊断。

---

# 1. 项目定位

传统系统通常存在两类数据平台：

1. **业务 / 运营数据平台**
   - 用户
   - 订单
   - 支付
   - 营销
   - 渠道
   - 活动
   - GMV
   - DAU / MAU
   - 转化率

2. **监控 / 可观测性平台**
   - Metrics
   - Logs
   - Traces
   - Alerts
   - Deployment Events
   - Infrastructure Metrics

传统 BI 可以回答：

> 今天 GMV 是多少？

传统监控系统可以回答：

> payment-service 的错误率是多少？

本平台希望进一步回答：

> **为什么今天 GMV 下降了？**

并自动完成：

```text
GMV下降
  ↓
订单量 / 支付成功率分析
  ↓
定位异常时间段
  ↓
关联 payment-service
  ↓
查询错误率 / P95 / P99
  ↓
查询日志
  ↓
查询 Trace
  ↓
查询发布记录
  ↓
定位可能根因
  ↓
输出证据链
```

因此，本项目的核心不是单纯的“AI 查数据库”，而是：

> **AI 数据查询 + AI 数据分析 + AI 可观测性分析 + AI 根因诊断**

---

# 2. 核心设计原则

## 2.1 AI 不直接操作底层数据库

不采用：

```text
用户
 ↓
LLM
 ↓
自由生成 SQL
 ↓
生产数据库
```

而采用：

```text
用户
 ↓
Agent
 ↓
Semantic Layer
 ↓
Query Registry / Tool
 ↓
Query Guard
 ↓
Data Source
```

Agent 负责：

- 理解用户意图
- 拆解问题
- 选择工具
- 生成查询计划
- 组织查询结果
- 跨数据源分析
- 输出最终结论

Tool 负责：

- 真正执行 SQL
- 查询 Metrics
- 查询 Logs
- 查询 Trace
- 查询发布记录
- 权限校验
- 数据脱敏
- 查询限制
- 审计

---

## 2.2 高频问题走确定性查询

对于高频问题：

```text
今天 DAU 是多少？
最近 7 天新增用户趋势？
最近一个月支付成功率？
订单接口最近一小时错误率？
order-service P95 是多少？
```

优先调用提前开发并验证过的：

- Query Template
- Metric Tool
- Log Tool
- Trace Tool

而不是每次让 AI 临时生成查询。

---

## 2.3 长尾问题才动态生成查询

如果 Query Registry 中不存在对应能力：

```text
用户问题
 ↓
Agent
 ↓
Metadata / Schema
 ↓
AI 生成 SQL / Query
 ↓
Query Validator
 ↓
Query Guard
 ↓
执行
```

这样同时兼顾：

- 稳定性
- 灵活性
- 安全性

---

## 2.4 AI 的结论必须有 Evidence

对于诊断问题：

```text
为什么订单接口变慢？
为什么支付成功率下降？
为什么 GMV 下跌？
```

AI 不直接猜测。

每个结论都应该能追溯到：

- Metric
- Log
- Trace
- SQL Result
- Deployment Event
- Incident
- Runbook

最终形成：

```text
Conclusion
+
Evidence
+
Timeline
+
Related Trace / Log / Metric
```

---

# 3. 整体架构

```text
┌───────────────────────────────────────┐
│          Interaction Layer            │
│                                       │
│ Chat / Dashboard / Copilot / Report   │
└──────────────────┬────────────────────┘
                   │
                   ↓
┌───────────────────────────────────────┐
│          AI Agent Gateway             │
│                                       │
│ Auth / Context / Session / Streaming  │
│ Intent / Permission / Trace ID        │
└──────────────────┬────────────────────┘
                   │
                   ↓
┌───────────────────────────────────────┐
│          Supervisor Agent             │
│                                       │
│ Intent Recognition                    │
│ Query Planning                        │
│ Tool Routing                          │
│ Multi-Agent Orchestration             │
└─────────────┬───────────────┬─────────┘
              │               │
              ↓               ↓
┌──────────────────────┐ ┌──────────────────────┐
│ Business Data Agent  │ │ Observability Agent  │
│                      │ │                      │
│ 运营 / BI / SQL       │ │ Metrics / Logs       │
│ 指标 / 趋势 / 分析     │ │ Trace / Alert        │
└───────────┬──────────┘ └───────────┬──────────┘
            │                        │
            └────────────┬───────────┘
                         ↓
┌───────────────────────────────────────┐
│          Semantic Layer               │
│                                       │
│ Metric Catalog                        │
│ Schema / Data Dictionary              │
│ Service Catalog                       │
│ Business Definitions                  │
│ Table Relationships                   │
│ Metric Relationships                  │
└──────────────────┬────────────────────┘
                   │
                   ↓
┌───────────────────────────────────────┐
│          Query / Tool Layer           │
│                                       │
│ Query Registry                        │
│ SQL Template Tool                     │
│ Dynamic SQL Tool                      │
│ Metrics Query Tool                    │
│ Logs Query Tool                       │
│ Trace Query Tool                      │
│ Deployment Query Tool                 │
│ Knowledge / RAG Tool                  │
└──────────────────┬────────────────────┘
                   │
                   ↓
┌───────────────────────────────────────┐
│          Governance Layer             │
│                                       │
│ RBAC / RLS / CLS                      │
│ Query Guard                           │
│ Masking                               │
│ Rate Limit                            │
│ Timeout                               │
│ Audit                                 │
└──────────────────┬────────────────────┘
                   │
                   ↓
┌───────────────────────────────────────┐
│              Data Layer               │
│                                       │
│ MySQL / PostgreSQL / ClickHouse       │
│ Data Warehouse / Data Lake            │
│ Prometheus / VictoriaMetrics          │
│ OpenObserve / Elasticsearch           │
│ OpenTelemetry Trace                   │
│ CI/CD / Deployment Events             │
└───────────────────────────────────────┘
```

---

# 4. Agent 设计

建议采用多 Agent，而不是单一超级 Agent。

```text
                  Supervisor Agent
                         │
       ┌─────────────────┼─────────────────┐
       ↓                 ↓                 ↓
Business Agent   Observability Agent   Knowledge Agent
       │                 │                 │
       ↓                 ↓                 ↓
SQL / BI          Metrics / Logs       文档 / Runbook
指标分析           Traces / Alerts      历史事故
趋势分析           Deployments          SOP / FAQ
```

---

## 4.1 Supervisor Agent

负责：

- 判断用户意图
- 判断问题属于哪个领域
- 拆解复杂任务
- 调度子 Agent
- 管理上下文
- 合并多 Agent 结果
- 控制执行步骤
- 输出最终回答

例如：

```text
用户：
为什么昨天支付金额下降了 20%？
```

Supervisor 规划：

```text
1. Business Agent 查询支付金额趋势
2. 查询订单量
3. 查询支付成功率
4. 定位异常时间段
5. Observability Agent 查询 payment-service
6. 查询 Metrics
7. 查询 Logs
8. 查询 Trace
9. 查询 Deployment
10. 汇总证据
```

---

## 4.2 Business Data Agent

负责：

- 自然语言 → 业务查询
- 业务指标查询
- 趋势分析
- 同比 / 环比
- TopN
- 漏斗分析
- 用户 / 订单 / 支付 / 营销数据查询
- Text-to-SQL
- 图表数据生成

典型问题：

```text
最近 7 天新增用户趋势？
昨天 GMV 为什么下降？
哪个渠道转化率最高？
最近一个月退款率变化？
```

---

## 4.3 Observability Agent

负责：

- Metrics 查询
- Log 查询
- Trace 查询
- Alert 查询
- Deployment 查询
- 服务依赖分析
- 异常时间定位
- Root Cause Analysis

典型问题：

```text
为什么订单接口突然变慢？
为什么 payment-service 错误率升高？
这个订单失败对应哪个 Trace？
某版本上线后错误率是否增加？
```

---

## 4.4 Knowledge Agent

负责查询：

- Runbook
- 故障处理手册
- SOP
- 架构文档
- 历史 Incident
- 服务说明
- API 文档
- 数据指标说明

用于辅助 Agent 理解：

```text
某指标如何计算
某服务依赖哪些服务
某异常通常如何排查
某错误码代表什么
```

---

# 5. Semantic Layer

Semantic Layer 是整个系统最关键的基础设施之一。

它负责告诉 AI：

> 公司内部的数据到底是什么意思。

---

# 6. 业务数据语义层

不能只给 AI：

```text
users
orders
payment_record
```

而应该定义完整指标。

例如：

```yaml
metric: daily_new_users

name: 新增用户数

description:
  指定时间范围内第一次完成注册的用户数量

source:
  table: users
  time_field: created_time

aggregation:
  count_distinct: user_id

dimensions:
  - channel
  - region
  - platform
  - device

filters:
  exclude:
    - test_account
    - internal_employee

timezone:
  Asia/Shanghai
```

---

## 6.1 指标目录 Metric Catalog

包含：

- 指标名称
- 指标定义
- 数据来源
- 计算公式
- 时间字段
- 时间粒度
- 可用维度
- 默认过滤条件
- Owner
- 数据权限

典型指标：

```text
DAU
MAU
新增用户
GMV
订单数
支付成功率
退款率
客单价
转化率
留存率
```

---

# 7. 监控数据语义层

监控数据同样需要 Semantic Layer。

---

## 7.1 Service Catalog

例如：

```yaml
service: order-service

team: order-team

environment:
  - production
  - staging

repository:
  order/order-service

dependencies:
  - user-service
  - payment-service
  - redis
  - mysql

metrics:
  - request_count
  - error_rate
  - latency_p95
  - latency_p99
```

---

## 7.2 Metric Catalog

例如：

```yaml
metric:
  http_request_duration_seconds

description:
  HTTP 请求耗时

labels:
  - service
  - route
  - method
  - status_code
  - instance
  - environment
```

---

## 7.3 Log Schema

统一日志字段：

```text
timestamp
service
environment
level
trace_id
span_id
request_id
user_id
order_id
error_code
message
version
```

---

## 7.4 Trace Schema

例如：

```text
Gateway
  ↓
Order Service
  ↓
Payment Service
  ↓
MySQL
```

每一个 Span 记录：

```text
trace_id
span_id
parent_span_id
service
operation
duration
status
error
timestamp
```

---

# 8. Query Registry

Query Registry 用于管理经过人工验证的高频查询能力。

---

## 8.1 业务查询模板

例如：

```yaml
name:
  query_daily_new_users

description:
  查询指定时间范围新增用户趋势

parameters:
  - start_time
  - end_time
  - channel

sql:
  SELECT
      DATE(created_time),
      COUNT(DISTINCT user_id)
  FROM users
  WHERE created_time BETWEEN :start_time AND :end_time
    AND channel = :channel
  GROUP BY DATE(created_time)
```

AI 只负责：

```text
识别 Query
+
生成 Parameters
```

不负责修改 SQL。

---

## 8.2 监控查询模板

例如：

```text
get_service_error_rate

get_service_p95_latency

get_service_p99_latency

get_service_qps

get_service_cpu

get_service_memory

get_error_logs

get_trace_by_trace_id

get_deployment_events
```

底层可以分别转换为：

```text
PromQL
LogQL
SQL
TraceQL
Elasticsearch DSL
```

---

# 9. 高频问题与长尾问题双通道

```text
                  User Query
                      │
                      ↓
                 AI Intent
                      │
                      ↓
              Query Registry
               /           \
            Hit             Miss
             │               │
             ↓               ↓
      Parameter Extract   Metadata
             │               │
             ↓               ↓
        Query Template    AI Generate Query
             │               │
             │          Query Validator
             │               │
             └───────┬───────┘
                     ↓
                 Query Guard
                     ↓
                  Execute
```

---

## 9.1 高频问题

例如：

```text
今天 DAU 多少？
```

执行：

```text
query_dau
```

---

## 9.2 长尾问题

例如：

```text
最近一个月广东地区，
广告渠道进入、
使用 iPhone、
退款次数大于两次的用户消费情况。
```

执行：

```text
Agent
 ↓
Metric Catalog
 ↓
Schema
 ↓
Table Relationship
 ↓
Generate SQL
 ↓
SQL AST Validator
 ↓
Query Guard
 ↓
Database
```

---

# 10. Tool Layer

建议至少设计以下工具。

```text
AI Tools
│
├── Business Data
│   ├── MetricQueryTool
│   ├── DimensionQueryTool
│   ├── SqlTemplateTool
│   └── DynamicSqlTool
│
├── Observability
│   ├── MetricsQueryTool
│   ├── LogsQueryTool
│   ├── TraceQueryTool
│   ├── AlertQueryTool
│   └── DeploymentQueryTool
│
├── Metadata
│   ├── SchemaTool
│   ├── MetricCatalogTool
│   ├── ServiceCatalogTool
│   └── DataDictionaryTool
│
└── Knowledge
    ├── RunbookTool
    ├── IncidentTool
    └── RAGTool
```

---

# 11. 核心诊断流程

例如用户：

```text
为什么 14:20 ~ 14:40 下单接口变慢？
```

Agent 自动执行：

```text
1. 查询 order-service P95 / P99
2. 查询 QPS
3. 查询错误率
4. 查询 CPU
5. 查询 Memory
6. 查询 GC
7. 查询 DB Span
8. 查询 Slow SQL
9. 查询 Error Logs
10. 查询 Trace
11. 查询 Deployment Events
12. 关联时间线
13. 生成 RCA
```

可能得到：

```text
14:25
P95 由 300ms 升到 2.8s

↓

CPU / Memory 正常

↓

MySQL Span
50ms → 2.1s

↓

发现 Slow SQL
执行时间约 1.8s

↓

14:18
部署 v2.4.1

↓

v2.4.1 修改订单查询逻辑
```

最终 AI 输出：

```text
14:20 后订单接口 P95 明显升高。

主要耗时集中在 MySQL 查询，
对应 Slow SQL 执行时间约 1.8s。

14:18 系统发布 v2.4.1，
异常时间与发布时间高度相关。

CPU、Memory、网络指标未出现明显异常。

当前证据表明：
v2.4.1 中新增的订单查询 SQL
是本次接口延迟升高的重要关联因素。
```

同时附带：

```text
Metric
Log
Trace
Deployment
SQL
```

作为 Evidence。

---

# 12. 运营数据与监控数据跨域分析

本项目最大的价值不是单独查数据，而是：

```text
Business Data
        +
Observability Data
```

例如：

```text
为什么昨天 GMV 下降？
```

Agent：

```text
GMV
 ↓
订单数
 ↓
支付成功率
 ↓
发现 14:00 ~ 16:00 异常
 ↓
payment-service
 ↓
错误率明显升高
 ↓
查询 Logs
 ↓
大量 timeout
 ↓
查询 Trace
 ↓
第三方支付接口耗时升高
 ↓
生成根因分析
```

这使系统从：

```text
AI Data Query
```

升级为：

```text
AI Data Analysis
+
AI Root Cause Analysis
```

---

# 13. 统一关联 ID

为了实现业务数据和监控数据联动，需要统一：

```text
trace_id
request_id
user_id
order_id
device_id
service
environment
version
deployment_id
```

例如：

```text
order_id = 10086
       ↓
Business Data
       ↓
request_id
       ↓
trace_id = abc
       ↓
Order Service
       ↓
Payment Service
       ↓
Error Log
       ↓
deployment_version = v2.4.1
```

这样 Agent 才可以从：

```text
业务异常
```

一路追踪到：

```text
系统异常
↓
服务
↓
Trace
↓
日志
↓
版本
↓
根因
```

---

# 14. 数据安全与 Query Guard

LLM 不负责最终安全判断。

必须单独设计：

```text
LLM
 ↓
Query Validator
 ↓
Permission Engine
 ↓
Query Guard
 ↓
Query Executor
```

---

## 14.1 SQL 安全

至少包括：

```text
Read Only

SELECT Only

SQL AST Validation

禁止：
INSERT
UPDATE
DELETE
DROP
ALTER
TRUNCATE

Query Timeout

Maximum Rows

Maximum Scan

Sensitive Field Masking

Tenant Filter

Row Level Security

Column Level Security

Audit Log
```

---

## 14.2 监控查询安全

限制：

```text
最大查询时间范围

最大日志返回数量

最大 Trace 数量

Metric Query Complexity

并发查询数

Rate Limit

Timeout
```

---

# 15. 权限设计

建议权限粒度：

```text
User
 ↓
Role
 ↓
Data Permission
 ↓
Tool Permission
 ↓
Field Permission
```

支持：

```text
RBAC

Row Level Security

Column Level Security

Tenant Isolation

Environment Isolation
```

例如：

```text
普通运营人员
只能查询业务指标

研发人员
可以查询对应服务日志

研发负责人
可以查询团队服务 Trace

管理员
可以查看完整诊断链路
```

---

# 16. 审计系统

记录：

```text
user_id

session_id

question

agent_plan

tool

tool_parameters

generated_sql

query_duration

returned_rows

trace_id

permission_result

final_answer

timestamp
```

实现：

```text
谁
在什么时候
问了什么
Agent 做了什么
查了什么数据
最终返回了什么
```

全部可追溯。

---

# 17. AI 可观测性

Agent 自身也需要监控。

建议记录：

```text
Agent Trace

LLM Call

Token Usage

Tool Call

Tool Latency

Tool Error

Retry

SQL Query

Prompt Version

Model Version

Final Answer
```

用于分析：

```text
为什么回答错误
为什么没有查到数据
为什么调用了错误 Tool
为什么 Token 消耗过高
为什么某个 Agent 执行慢
```

---

# 18. Evaluation

建立企业自己的评测集。

建议最少：

```text
30 ~ 50 个问题
```

后续扩展到：

```text
100+
```

类型：

```text
指标查询

趋势查询

SQL 查询

日志查询

Trace 查询

异常诊断

多轮追问

权限测试

越权测试

错误问题
```

评测指标：

```text
Intent Accuracy

Tool Selection Accuracy

SQL Accuracy

Result Accuracy

Evidence Accuracy

Permission Accuracy

Latency

Token Cost
```

---

# 19. 推荐技术栈

如果团队以前端 / Node 为主：

## Frontend

```text
Vue 3
Nuxt 3
TypeScript
ECharts
SSE / WebSocket
```

## AI Gateway / Backend

```text
NestJS
```

负责：

```text
Auth
RBAC
API
Tool Gateway
Query Guard
Audit
Streaming
```

## Agent

```text
LangGraph.js
```

实现：

```text
Supervisor Agent

Business Agent

Observability Agent

Knowledge Agent

State

Checkpoint

Human In The Loop
```

---

## 数据库

```text
PostgreSQL
MySQL
ClickHouse
```

---

## Observability

```text
OpenTelemetry
+
OpenObserve
```

也可以接：

```text
Prometheus
Grafana
Elasticsearch
VictoriaMetrics
Jaeger
Tempo
```

---

## Knowledge / RAG

可选：

```text
PostgreSQL + pgvector

Qdrant

Milvus
```

---

# 20. 推荐项目技术架构

```text
Frontend
Vue3 / Nuxt3
ECharts
SSE
      │
      ↓
AI Gateway
NestJS
      │
      ↓
LangGraph.js
      │
      ├── Supervisor Agent
      │
      ├── Business Agent
      │
      ├── Observability Agent
      │
      └── Knowledge Agent
      │
      ↓
Tool Gateway
NestJS / MCP
      │
      ├── SQL Tool
      ├── Metrics Tool
      ├── Logs Tool
      ├── Trace Tool
      ├── Deployment Tool
      └── RAG Tool
      │
      ↓
Governance
      │
      ├── RBAC
      ├── Query Guard
      ├── Data Masking
      ├── Rate Limit
      └── Audit
      │
      ↓
Data Sources
      │
      ├── PostgreSQL
      ├── MySQL
      ├── ClickHouse
      ├── Prometheus
      ├── OpenObserve
      └── OpenTelemetry
```

---

# 21. 核心功能清单

## P0：必须实现

### AI 对话

- 自然语言查询
- 多轮追问
- 上下文保持
- 流式输出

### Business Data

- Metric Query
- Query Registry
- SQL Template
- Dynamic SQL
- Schema Metadata
- Metric Catalog

### Observability

- Metrics Query
- Logs Query
- Trace Query
- Deployment Query

### Governance

- RBAC
- Query Guard
- SQL Validator
- Data Masking
- Query Timeout
- Audit Log

### Agent

- Supervisor Agent
- Business Agent
- Observability Agent

---

## P1：重要增强

- Knowledge Agent
- Runbook RAG
- Incident RAG
- Service Catalog
- 多 Agent 协作
- Agent Checkpoint
- Human In The Loop
- Evidence 引用
- 图表自动生成
- RCA 根因诊断
- 跨数据源分析

---

## P2：高级能力

- 自动异常检测
- 自动事件诊断
- Agent 自动生成调查报告
- 自动生成 Incident
- 自动通知研发人员
- 自动生成修复建议
- AI Evaluation
- Prompt / Model Version
- Agent Trace
- Cost Monitoring

---

# 22. 分阶段落地方案

## Phase 1：AI 数据查询

完成：

```text
自然语言
 ↓
Agent
 ↓
Query Registry
 ↓
SQL
 ↓
运营数据库
```

重点解决：

```text
业务数据问答
指标查询
趋势分析
```

---

## Phase 2：Semantic Layer

完成：

```text
Metric Catalog

Data Dictionary

Schema

Table Relationship

Business Definition
```

提高：

```text
SQL 准确率
指标准确率
```

---

## Phase 3：Observability

接入：

```text
Metrics

Logs

Traces

Deployments
```

实现：

```text
服务监控问答
```

---

## Phase 4：RCA

实现：

```text
Business Data
+
Observability
```

跨域分析：

```text
业务异常
 ↓
系统异常
 ↓
服务异常
 ↓
Trace
 ↓
Log
 ↓
Deployment
 ↓
Root Cause
```

---

## Phase 5：Agent Platform

进一步建设：

```text
Multi-Agent

Evaluation

Human In The Loop

Agent Trace

Prompt Management

Model Routing

Cost Control
```

---

# 23. 面试时项目核心亮点

这个项目不要只介绍成：

> 使用 AI 查询数据库。

更合适的项目定位是：

> **企业 AI 数据分析与智能诊断平台**

核心亮点包括：

### 1. Semantic Layer

解决：

```text
AI 不理解公司业务语义
```

---

### 2. Query Registry

解决：

```text
LLM 动态 SQL 不稳定
```

采用：

```text
高频查询 → 固定 Query
长尾查询 → Dynamic SQL
```

---

### 3. Multi-Agent

拆分：

```text
Business Agent

Observability Agent

Knowledge Agent
```

---

### 4. Cross-Domain RCA

连接：

```text
运营数据
+
Metrics
+
Logs
+
Trace
+
Deployment
```

完成：

```text
从业务指标下降
定位到具体技术根因
```

---

### 5. Evidence-Based AI

AI 结论必须对应：

```text
SQL Result

Metric

Log

Trace

Deployment
```

避免：

```text
AI 幻觉式诊断
```

---

### 6. Enterprise Governance

支持：

```text
RBAC

Query Guard

Data Masking

Audit

Rate Limit

Tenant Isolation
```

保证 AI 能够真正进入生产系统。

---

# 24. 一句话总结架构

传统方案：

```text
用户
→ AI
→ SQL
→ 数据库
```

企业方案：

```text
用户
→ Supervisor Agent
→ Semantic Layer
→ Query Registry
→ Tool
→ Query Guard
→ Business / Observability Data
→ Evidence
→ Multi-Agent Analysis
→ Final Answer
```

最终形成：

> **运营数据告诉 AI“发生了什么”，监控数据告诉 AI“为什么发生”，Agent 将两类数据关联起来，完成企业级数据分析与智能根因诊断。**
