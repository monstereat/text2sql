# 实施计划：企业微信 `@tosql` 数据查询与分析（兼容 `@rag`）

## 已确认上下文

- 相关模块：FastAPI lifespan、运行配置、Text2SQL query 路由、证据型经营分析。
- 现有行为与约束：查询通过 `app.api.routes.query.query` 执行；SQL 工具只读；应用状态库记录查询会话；RAG 仓库使用 AIBot WebSocket 长连接。
- 不确定项：官方文档网页无法读取；实现按 RAG 仓库的协议构造器和本地 WebSocket 测试逐字段迁移。

## 方案

- 数据流：AIBot WebSocket → 订阅/心跳/回调 → UserID 白名单与消息去重 → 快速确认 → 注入由群聊与用户标识哈希得到的 session ID → 调用现有 query 路由 → 格式化结果和证据型分析 → `aibot_send_msg` 异步回复并等待确认。
- 接口边界：WebSocket 客户端只依赖注入的查询回调；FastAPI lifespan 负责启动和停止；不增加 HTTP 公开路由。
- 兼容性与回退：缺少凭据、白名单为空或自动启动关闭时机器人保持关闭，普通 HTTP Text2SQL 不受影响。关闭 `WECOM_AIBOT_AUTOSTART` 可停用机器人。
- 协议字段对照：订阅 `aibot_subscribe` 的 `headers.req_id` 和 `body.bot_id/secret`；入站处理 `aibot_msg_callback` 的 `headers.req_id` 与 `body.msgid/aibotid/chatid/chattype/from.userid/msgtype/text.content`；欢迎消息使用 `aibot_respond_welcome_msg` 的 `body.msgtype/text.content`；心跳 `ping` 的 `headers.req_id`；快速回复 `aibot_respond_msg` 的 stream；最终回复 `aibot_send_msg` 使用 SDK 的 `aibot_send_msg_<timestamp>_<random>` 请求 ID 和 `body.chatid/msgtype/markdown.content`，并等待对应 `errcode` 确认，不发送额外 `chat_type` 字段。
- 依赖：复用 `uvicorn[standard]` 已声明的 `websockets`；为自动识别 SOCKS 代理补充 `python-socks[asyncio]`。

## 文件清单

| 文件 | 操作 | 原因 | 对应 AC |
| --- | --- | --- | --- |
| `app/config.py` | modify | 增加 AIBot 环境配置 | AC-01、AC-03 |
| `app/infrastructure/wecom_aibot.py` | add | 实现协议、重连、心跳、去重、授权和回复 | AC-01、AC-03 |
| `app/api/main.py` | modify | 在应用生命周期启动/停止机器人并注入查询回调 | AC-01、AC-03 |
| `app/workflows/insights.py` | modify | 让“行情分析/市场分析”触发既有分析工作流 | AC-02 |
| `.env.example` | modify | 记录非敏感配置项名称 | AC-01、AC-03 |
| `README.md` | modify | 说明配置、使用方式和只读边界 | AC-01、AC-02、AC-03 |
| `tests/test_wecom_aibot.py` | add | 验证协议与查询消息闭环 | AC-01、AC-03 |
| `tests/test_insights.py` | modify | 验证中文市场分析意图 | AC-02 |
| `ROADMAP.md` | modify | 记录已验证的进度 | AC-01、AC-02、AC-03 |
| `specs/README.md` | add | 约定本目录变更工件命名与内容 | — |
| `specs/001-wecom-query-bot/spec.md` | add | 记录需求和验收范围 | — |
| `specs/001-wecom-query-bot/plan.md` | add | 记录实施边界与文件清单 | — |
| `specs/001-wecom-query-bot/tasks.md` | add | 分解实现与验证步骤 | — |
| `specs/001-wecom-query-bot/verify.md` | add | 记录实际验证结果 | — |

## 执行顺序

1. 实现协议适配、配置与 FastAPI lifespan 生命周期；新增本地协议和权限测试。
2. 接通现有查询回调、回复格式和中文分析触发；补充对应回归测试。
3. 补充使用说明，执行项目要求的验证，审查 Diff 后更新 ROADMAP。

## 验证计划

| 层级 | 命令或操作 | 通过条件 |
| --- | --- | --- |
| targeted unit | `pytest tests/test_wecom_aibot.py tests/test_insights.py` | 退出码为 0 |
| full unit | `pytest` | 全部通过 |
| lint | `ruff check .` | 退出码为 0 |
| harness | `python scripts/evaluate_harness.py` | 固定行为用例通过 |
| mock query/safety | `python scripts/evaluate.py --mode mock` | 固定 Mock 集通过 |
| diff | `git diff --check` | 退出码为 0；原有改动保留 |

## 执行控制

- 状态恢复：off
- 独立审查：off
- 分支策略：保留当前 `main`，不切换分支
- 提交策略：none

## 风险与回退

- 风险：外部 AIBot 真实联调仍依赖用户环境中的 BotID、Secret 和企业微信配置；本地模拟只验证协议行为。
- 风险：市场分析只使用当前业务库，不能回答缺少业务数据支持的实时证券行情。
- 回退方式：关闭 `WECOM_AIBOT_AUTOSTART`；代码可通过本次 Diff 单独审阅和回退，不触碰用户已有修改。

## 审批

- Plan 状态：approved
- 批准人：主人
- 批准时间：2026-12-05（Asia/Shanghai）
- 审批证据：用户回复“帮我改”，批准按前述推荐的只读业务数据方案实施。
