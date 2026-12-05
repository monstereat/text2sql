# 验证记录：企业微信 `@tosql` 数据查询与分析（兼容 `@rag`）

## 范围与 Diff

- 计划内文件：配置、FastAPI lifespan、WeCom AIBot 适配器、分析意图、示例配置、README、定向测试、ROADMAP 和本目录变更工件。
- 实际新增涉改文件：`app/infrastructure/wecom_aibot.py`、`tests/test_wecom_aibot.py`、`specs/README.md` 及本目录工件。
- 范围门禁：pass；实际代码修改均对应 AC-01 至 AC-03。
- 无关改动：本任务未编辑既有 `.DS_Store`、`.obsidian/` 或 `Text2SQL_运营助手_问题解答.md`；保留了任务开始前 `ROADMAP.md` 中的用户修改。

## 自动验证

| 验证 | 命令／操作 | 结果 | 证据 |
| --- | --- | --- | --- |
| targeted unit | `./.venv/bin/pytest tests/test_wecom_aibot.py` | pass | 7 passed |
| insight intent | `./.venv/bin/pytest tests/test_insights.py -k 'intent or market'` | pass | 16 passed |
| full unit | `WECOM_AIBOT_AUTOSTART=false ./.venv/bin/pytest` | pass | 882 passed |
| lint | `./.venv/bin/ruff check .` | pass | All checks passed |
| compile | `./.venv/bin/python -m compileall -q app tests` | pass | Exit code 0 |
| harness | `WECOM_AIBOT_AUTOSTART=false ./.venv/bin/python scripts/evaluate_harness.py --report /private/tmp/text2sql-wecom-harness.json > /private/tmp/text2sql-wecom-harness.stdout` | pass | 3/3 |
| mock query/safety | `WECOM_AIBOT_AUTOSTART=false ./.venv/bin/python scripts/evaluate.py --mode mock --quiet --report /private/tmp/text2sql-wecom-mock.json > /private/tmp/text2sql-wecom-mock.stdout` | pass | queries 200/200; clarifications 8/8; safety 420/420 |
| diff | `git diff --check` | pass | Exit code 0 |

## 验收标准追踪

| AC | 结果 | 验证证据 | 备注 |
| --- | --- | --- | --- |
| AC-01 | pass | 机器人查询闭环、FastAPI lifespan、稳定隔离 session 测试；全量 pytest | 真实企业微信连接需运行环境配置凭据后联调 |
| AC-02 | pass | `行情分析`/`市场分析` 意图测试；分析继续使用现有结果证据校验 | 不支持无业务数据依据的证券实时行情 |
| AC-03 | pass | 白名单拒绝、去重、断线重连、停止清理和只读查询回归 | 白名单为空或自启动关闭时机器人不连接 |

## 例外与风险

- 首次沙箱内全量 pytest 因缺少 tiktoken 编码缓存和 DNS 限制失败；用户批准网络访问后完整重跑，最终 878 项全部通过。
- 企业微信群聊真实回调已验证：`bot_id_matches=True`、`chat_type=group`；最终回复获得企业微信确认。群聊普通文本只有在真实 @ 提及机器人时才触发回调，复制的 `@tosql` 纯文本不会送达 AIBot。
- 证券实时行情、业务库写操作和生产部署不在本次范围。

## 结论

- 状态：ready_for_review
- 审查人：Codex
- 审查时间：2026-12-05（Asia/Shanghai）
- 人工验收证据：待主人按部署环境配置后验证真实企业微信消息。
