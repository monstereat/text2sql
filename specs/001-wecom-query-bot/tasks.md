# 任务清单：企业微信 `@tosql` 数据查询与分析（兼容 `@rag`）

## T001：实现企业微信 AIBot 连接和查询接入

- 依赖：无
- 允许文件：`app/config.py`、`app/infrastructure/wecom_aibot.py`、`app/api/main.py`、`.env.example`、`tests/test_wecom_aibot.py`
- 操作：实现连接生命周期、订阅帧、心跳、断线重连、白名单、去重、会话隔离、快速确认、查询调用和异步回复。
- 对应 AC：AC-01、AC-03
- 验证：`pytest tests/test_wecom_aibot.py`
- 完成定义：本地模拟连接覆盖合法查询、未授权用户、重复消息和关闭清理；普通查询路由未改变。
- 状态：done

## T002：接通中文行情分析并补充说明

- 依赖：T001
- 允许文件：`app/workflows/insights.py`、`tests/test_insights.py`、`README.md`
- 操作：将“行情分析/市场分析”纳入现有证据型分析意图；说明机器人只能分析查询到的业务数据。
- 对应 AC：AC-02
- 验证：`pytest tests/test_insights.py`
- 完成定义：关键词触发回归通过，分析生成继续经过已有证据校验。
- 状态：done

## T003：完整回归与进度记录

- 依赖：T001、T002
- 允许文件：`ROADMAP.md`、`specs/001-wecom-query-bot/verify.md`
- 操作：运行计划中的完整验证、审查本次 Diff、记录测试结果和限制。
- 对应 AC：AC-01、AC-02、AC-03
- 验证：`pytest`、`ruff check .`、`python scripts/evaluate_harness.py`、`python scripts/evaluate.py --mode mock`、`git diff --check`
- 完成定义：所有验证通过或如实记录失败；ROADMAP 只标记已实现并验证的范围。
- 状态：done
