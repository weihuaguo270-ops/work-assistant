# 企业内部智能工作助手（work-assistant）

企业内部智能工作助手，提供个人知识库与文档 Agent 工作区，以及报销办理。

个人知识库是当前主要工作区。员工可以批量导入文件或文件夹、阅读和编辑文档、用关键词和标签检索资料，并在文档会话中与 Agent 讨论。报销办理提供政策校验与人工复核流程。

## 能力与边界

| 能力 | 边界 |
|---|---|
| 管理个人文档，在限定范围内让 Agent 检索、分析并经授权更新 | 工号用于原型数据隔离，企业认证需另行接入 |
| 按政策和表单约束办理报销，保留决策与审批证据 | 不把合成任务、离线指标或沙箱成功率写成生产业务成功率 |
| 受控调用工具、记录 Format B 轨迹、支持回归验收 | 不把仓库包装成通用 Agent 平台、自动根因诊断或云 APM |

当前证据是可部署、可评测的工程原型，包含合成任务与 `external_real_sandbox`。GitHub 写入和 PR 生命周期在沙箱中是真实演练，但不代表生产用户、真实流量或企业权限体系已经接入。

## 办公场景

### 个人知识库与文档 Agent

1. 导入文件或整个文件夹，在文档库中按关键词和标签查找资料。
2. 打开文档阅读或编辑，选中文字引用到 Agent 对话。每篇文档有独立的会话列表，工作区另有通用会话。对话会逐步显示工具活动和回答。
3. Agent 默认只读取资料。要把讨论结果写入当前文档，需在发送时明确授权，服务端会校验目标文档及其版本。可查看历史版本，并将旧版本恢复为一个新版本。

在仓库根目录用 Python 3.10 或更新版本启动本地工作区。

```bash
python -m pip install -e ".[service]"
python -m react_agent.server --host 127.0.0.1 --port 8765
```

打开 [个人知识库](http://127.0.0.1:8765/ui)，输入测试工号并导入一份测试文档。Agent 对话需要配置模型提供方凭据，例如 DeepSeek 的 `DEEPSEEK_API_KEY`。手动导入、检索和编辑可独立使用。[模型配置示例](llm_config.example.json)

导入会将提取后的内容保存到库中，本机源文件的后续修改需再次导入才能进入资料库。文档与版本使用 SQLite，聊天记录按工号保存到本地。工号用于划分原型数据，企业身份需要接入认证系统。将 `REACT_AGENT_PERSONAL_KB_DIR` 指向单独的目录可隔离本地演示数据。

### 报销办理

员工提交报销信息，助手按政策和表单约束完成校验，必要时由 `route_review` 分拣到人工复核，再由通过权限闸门且绑定单据版本与 `decision_hash` 的 `resolve_review` 完成批准、拒绝或升级，同时落盘审批审计和可回放轨迹。当前是可部署工程原型，不代表生产 SLA。入口与评测：

```bash
python demos/demo_expense_workflow.py
python scripts/eval/acceptance/run_expense_business_eval.py --split dev
```

独立申请人表单与运营台由 FastAPI 提供：配置现有 `REACT_AGENT_DATABASE_URL`（处理人另配 `REACT_AGENT_EXPENSE_CASE_ACTORS_FILE`）后运行 `react-agent-api --host 127.0.0.1 --port 8765`。浏览器打开 `http://127.0.0.1:8765/expense` 可保存草稿、提交、刷新审批结果与同一单工单时间线；打开 `/expense/ops` 可查看有权待审队列并认领/转派/绑定审批结案。S7 与 S8 均已完成；S8 为**原型验收 complete**，**不是生产可发布**，见 [最终汇总](docs/specs/expense/evidence/s8-final-acceptance.md)。

这些场景属于同一员工工作助手，复用 Agent 运行时、工具权限和服务基础设施。

`change-delivery`（受控变更交付）已独立且已停止，不再作为本仓业务线；本仓已移除其文档附录、demo、Skill 与专用测试入口。

## 跨仓质量闭环

工作助手产出轨迹后，质量配件按固定顺序消费：

```text
工作助手产出轨迹
  → trace-debugger：规则失败打标、scan/compare、CI
  → llm-eval-engine：过程/业务证据与失败门，输出 pass/review/hold
```

- [`trace-debugger`](https://github.com/weihuaguo270-ops/trace-debugger)：轨迹失败雷达与 CI 钩子，提供便宜、可解释、可回归的失败证据，不做最终发版裁决。
- [`llm-eval-engine`](https://github.com/weihuaguo270-ops/llm-eval-engine)：发版前自检，汇总过程、业务、失败门和性能证据，输出 `pass` / `review` / `hold`。
- 两个质量仓保持独立，不会合并成一个交付仓。

共享轨迹契约见 [`schemas/harness_trajectory.schema.json`](schemas/harness_trajectory.schema.json)。

## 运行与验收入口

```bash
# 本地 Agent 冒烟
python -m react_agent "用 calculator 算 17*19"

# 报销办理
python scripts/eval/acceptance/run_expense_business_eval.py --split dev

# 跨仓闭环验收
python scripts/eval/acceptance/run_portfolio_acceptance.py
```

运行时核心在 `src/react_agent/`，应用入口在 `src/react_agent/apps/`，演示在 `demos/`，评测在 `scripts/eval/`，轨迹契约在 `schemas/`。

## 项目命名与边界

| 名称 | 角色 | 边界 |
|---|---|---|
| 企业内部智能工作助手 / `work-assistant` | 仓库名与英文工作名 | 个人知识库与文档 Agent 工作区、报销办理 |
| `trace-debugger` | 质量配件 | 失败信号、规则回归、CI，不做最终裁决 |
| `llm-eval-engine` | 质量配件 | 发版前自检，输出 `pass/review/hold` |

仓库地址为 `https://github.com/weihuaguo270-ops/work-assistant`（原 `react-agent`）。Python 分发名 `react-agent`、包名 `react_agent`、`react-agent-*` 命令、`REACT_AGENT_*` 环境变量和既有 schema ID 保持兼容；本地目录可继续使用 `react-agent`。

报销办理 S0–S8 已完成原型验收。个人知识库 v1 的浏览器验收使用了模型替身，独立真实模型验证使用了合成资料。[合并记录](https://github.com/weihuaguo270-ops/work-assistant/pull/240)。

跨仓发布门槛「3 个项目、30 条真实任务、10 条独立 held-out」已放弃。现有离线验收、golden/故障/生产盲测入口和轨迹质量闭环保留为原型证据。不再为 `trace-debugger` 与 `llm-eval-engine` 补齐该门槛，也不把这两个评测仓写成简历上的第三项。放弃该门槛后，工作助手仍是工程原型，现有评测不构成生产可发布。

## 简历项目简介

企业内部智能工作助手（`work-assistant`）工程原型，面向需要管理个人资料和办理报销的员工。
个人知识库支持批量导入、检索、文档会话与选文引用，通过显式写入授权和版本校验控制 Agent 更新，并可恢复历史版本。
报销办理按政策和表单约束校验，异常或高风险单据进入人工复核，由审批人批准、拒绝或升级。
副作用操作经过 `permission_gate` / approval，审批绑定单据版本与 `decision_hash`，结果写入审计记录并可回放。
底层复用 Agent runtime、轨迹和评测闭环，接入 `trace-debugger` 与 `llm-eval-engine` 做发布前验收。
当前证据来自合成任务与 `external_real_sandbox`，定位为可部署、可评测原型，不承诺生产 SaaS、多租户或长期线上 SLA。

## 演示讲法

先导入一组测试资料，打开文档选中一段正文，让 Agent 结合引用分析。确认后授权更新文档，再从版本历史恢复。随后可演示一笔异常报销如何进入人工复核并保留审计记录。

## 进一步阅读

- 当前状态：[`docs/STATUS.md`](docs/STATUS.md)
- 应用方向：[`docs/features/application-direction.md`](docs/features/application-direction.md)
- 口径检查清单：[`docs/PORTFOLIO_POSITIONING_CHECKLIST.md`](docs/PORTFOLIO_POSITIONING_CHECKLIST.md)
- 架构：[`docs/architecture/core-architecture.md`](docs/architecture/core-architecture.md)
- 生产边界：[`docs/PRODUCTION_MATURITY.md`](docs/PRODUCTION_MATURITY.md)
