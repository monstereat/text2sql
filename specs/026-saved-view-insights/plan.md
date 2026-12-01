# 实施计划：常用视图按最新数据生成经营建议

## 已确认上下文

- 相关模块：`app/main.py` 的常用视图运行接口、`app/schemas.py` 的请求/响应模型、`app/insights.py` 的建议生成与证据复核、`app/static/index.html` 的常用视图界面、`tests/test_saved_views.py`。
- 现有行为与约束：常用视图运行保存的 SQL，使用当前筛选条件重新查询数据；它不重新识别业务意图。普通 Text2SQL 的经营建议只在用户要求建议时生成。已有 `generate_business_insights()` 会限制送模型的行数、校验建议引用并调用模型逐条复核。
- 不确定项：无。按已批准 Spec，建议针对整个筛选结果集生成，而非只根据当前分页。

## 方案

- 数据流／状态流：首次打开、应用手动筛选或应用自然语言筛选时，先按现有只读链路查询总数和当前页；再以相同筛选条件读取一个受 `query_max_rows` 和 1000 行共同限制的结果样本，调用现有建议生成器。生成器继续负责最多取 25 行、检查建议证据和逐条复核。翻页和 Excel 导出请求设置 `include_insights=false`，跳过额外读取与模型调用；页面保留当前筛选结果对应的建议。
- 接口或组件边界：`SavedViewRunRequest` 增加默认 `true` 的 `include_insights` 开关，`SavedViewRunResponse` 增加可空 `insights`。常用视图运行接口改为异步以等待现有分析函数；自然语言筛选接口继续复用该运行函数。建议失败时只返回 `status=unavailable`，不影响已成功查询的数据。
- 兼容性与回退：新字段均有默认值；旧客户端不传开关时仍会获得建议。页面显式关闭翻页/导出请求的建议生成。回退可移除该接口字段和调用，不涉及数据迁移或新增依赖。

## 文件清单

| 文件 | 操作 | 原因 | 对应 AC |
| --- | --- | --- | --- |
| `app/schemas.py` | modify | 为运行请求增加建议开关，并在运行响应中返回可选建议 | AC-01、AC-02、AC-03 |
| `app/main.py` | modify | 对筛选后的有界结果调用既有建议生成器，并在模型故障时降级；让自然语言筛选等待异步运行结果 | AC-01、AC-02 |
| `app/static/index.html` | modify | 显示建议；筛选操作触发更新，翻页和导出不重复生成并保留已生成建议 | AC-01、AC-03 |
| `tests/test_saved_views.py` | modify | 覆盖最新筛选数据、空数据、模型失败、跳过生成和自然语言入口行为 | AC-01、AC-02、AC-03 |
| `ROADMAP.md` | modify | 功能验证完成后同步记录阶段进度和验证结果 | AC-01、AC-02、AC-03 |
| `specs/026-saved-view-insights/spec.md` | modify | 保存已批准的需求与审批证据 | AC-01、AC-02、AC-03 |
| `specs/026-saved-view-insights/plan.md` | add | 记录获批实施范围和验证方案 | AC-01、AC-02、AC-03 |
| `specs/026-saved-view-insights/tasks.md` | add | 拆分可验证的实现任务 | AC-01、AC-02、AC-03 |
| `specs/026-saved-view-insights/verify.md` | add | 记录最终验证证据 | AC-01、AC-02、AC-03 |

## 执行顺序

1. 更新请求/响应模型和常用视图后端运行链路；按筛选条件读取有界完整结果集，复用建议生成与证据复核。
2. 更新前端触发方式和展示逻辑；通过开关避免翻页、导出重复调用模型。
3. 为常用视图 API 增加隔离的建议生成单测，并补齐异常和跳过分支。
4. 运行项目规定的验证，审阅 Diff，更新 `ROADMAP.md` 和验证记录。

## 验证计划

| 层级 | 命令或操作 | 通过条件 |
| --- | --- | --- |
| unit/API | `.venv/bin/pytest -q tests/test_saved_views.py tests/test_insights.py` | 常用视图新旧行为及建议状态用例通过 |
| lint | `.venv/bin/ruff check .` | 退出码为 0 |
| compile | `.venv/bin/python -m compileall -q app scripts` | 退出码为 0 |
| browser script syntax | 抽取页面内联脚本后运行 `node --check` | 退出码为 0 |
| full suite | `.venv/bin/pytest -q` | 全部测试通过 |
| mock evaluation | `.venv/bin/python scripts/evaluate.py --mode mock` | 固定 Mock 评测全部通过 |
| diff | `git diff --check` | 无空白错误，且改动均在本计划文件范围 |

## 执行控制

- 状态恢复：off；预计单次会话内完成，任务少于三个。
- 独立审查：off；当前是既有建议生成链路上的小范围接入。
- 分支策略：留在当前分支 `main`，不切换分支。
- 提交策略：none。

## 风险与回退

- 风险：新结果集的建议会增加查询延迟及模型调用成本；建议生成失败按 `unavailable` 返回，不影响查询结果。样本达到行数上限时沿用现有截断提示。
- 回退方式：撤销常用视图 API、模型及页面中的建议接入；无需迁移持久化数据。

## 审批

- Plan 状态：draft
- 批准人：
- 批准时间：
