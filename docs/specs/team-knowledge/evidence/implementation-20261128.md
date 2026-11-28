# 团队知识汇总原型：实现与验证范围

日期：2026-11-28（北京时间）。这是实现方验证记录，独立验收和真实企业环境验证仍待完成。阶段状态以 [progress.yaml](../progress.yaml) 为准。

## 本轮交付

- 企业工作区通过 OIDC 登录，使用 PostgreSQL 保存个人文档、授权、团队汇总和分析会话；本机工作区继续使用 SQLite 与本机会话文件。
- 作者选择资料可见范围，默认私密。团队汇总读取已授权源文档的最新保存版本，管理员按日期、标签和来源成员编排汇总及受众。
- 管理员生成一次性邀请码，成员登录后自行填码加入。邀请码使用安全随机数，数据库仅存摘要，7 天有效，可撤销，成功兑换一人后失效。降级或移除生成者会撤销其未消费邀请。
- 汇总 Agent 使用共享 ReAct、模型配置、工具进度和上下文预算；仅能搜索和阅读当前获准汇总，按用户、团队和汇总隔离会话。回答显示来源、版本与实际覆盖范围。
- 撤权、离队或移出范围后隐藏受影响的分析历史与标题，后续模型上下文排除失效内容。来源更新时旧分析标记过期。旧快照仅由作者确认迁移，不自动扩大共享范围。
- 个人工作区统一文件／文件夹导入，支持时间、标签和日期整理。网站视频读取仍处于规划阶段。

## 已运行的检查

| 检查 | 结果与范围 |
| --- | --- |
| 最新 main 交付分支复核 | 60 passed；团队接口、Chrome、个人库 E2E 与工具作用域。源码及测试与上述完整离线 CI 工作树逐字节一致 |
| 团队接口与 Chrome 完整流程 | 16 passed；真实隔离 PostgreSQL、OIDC 测试身份与模型替身 |
| P1 注册门禁测试 | 34 passed；门禁整体仍未通过，缺少 TK-P1-2 独立复验及企业 IdP 验证 |
| P2 注册门禁测试 | 15 passed；门禁整体仍未通过，缺少 TK-P2-2 独立复验 |
| 完整离线 CI 等价测试 | 1431 passed、11 skipped、4 failed，覆盖率 74.58% |
| 失败原因 | 两个文件重复收集的 example.com 公网放行断言；本机 DNS 返回 198.18.0.196，SSRF 守卫拒绝该测试网段。与先前环境问题一致，未修改守卫 |
| 静态及文档检查 | 全仓 Ruff、Node 语法与现有页面运行时测试、文档回归 5/5、严格语料基线、readiness 均通过 |

门禁原始结果随本轮记录保存：[P1 自测](P1-selftest.json)、[P2 自测](P2-selftest.json)。它们保留当时命令与本机路径，表明测试成功和整体阶段未完成是两个不同结论；阶段重跑会生成新的本机 artifacts。

一次性邀请测试覆盖摘要存储、随机碰撞重试、重启后兑换、普通成员权限、过期、撤销、角色降级、成功者断线重试、移除后禁止旧码重用、双人并发消费，以及消费失败时成员插入一起回滚。Chrome 覆盖管理员生成、成员输入无效码后更正、加入成功、私密资料授权、汇总分析、会话恢复和窄屏。

## 复现步骤

使用专用测试 PostgreSQL 数据库；测试会创建表、合成账号和资料，并注入临时故障触发器。不要指定日常业务数据库。

```bash
python -m pip install -e ".[cloud,test,browser]"
```

设置 `WORK_ASSISTANT_TEST_POSTGRES` 为专用数据库连接，设置 `WORK_ASSISTANT_TEST_CHROME` 为 Chrome 可执行文件路径，再运行：

```bash
python -m pytest tests/apps/docs_troubleshoot/test_team_knowledge.py tests/apps/docs_troubleshoot/test_team_knowledge_browser.py -q
python .codex/skills/spec-progress-workflow/scripts/spec_workflow.py gate --direction team-knowledge --stage P1
python .codex/skills/spec-progress-workflow/scripts/spec_workflow.py gate --direction team-knowledge --stage P2
```

未设置测试数据库或浏览器路径时，相应检查会跳过；普通离线 CI 的成功不能替代这些数据库与浏览器证据。上述门禁仍会报告未完成的独立验收项，不应修改状态以获取通过。

完整离线 CI 等价命令：

```bash
python -m pytest tests/ -q --ignore=tests/test_real_llm.py --ignore=tests/test_harness_closed_loop_decision.py --ignore=tests/evaluation/test_harness_closed_loop_decision.py --cov=react_agent --cov-report=term --cov-fail-under=35
```

测试运行使用隔离个人数据目录及 `REACT_AGENT_APPROVAL_MODE=auto_allow`，模型调用使用替身。以上不构成真实企业 IdP、真实模型分析质量、组织层级权限或生产容量验收；本轮没有实现部门、自定义角色、本机自动同步或视频解析。
