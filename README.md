<div align="center">

# work-assistant

**把网页资料整理成可检索的个人文档**

面向企业员工的个人知识库与文档 Agent 工作区。

[![CI](https://github.com/weihuaguo270-ops/work-assistant/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/weihuaguo270-ops/work-assistant/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[快速开始](#快速开始) · [个人知识库](#个人知识库) · [运行原理](#运行原理) · [配置](#配置) · [开发与文档](#开发与文档)

</div>

---

给 Agent 一个公开网页链接，指定读者、要保留的内容和文稿结构。Agent 读取网页、整理草稿，并根据正文建议主题标签。确认保存后，文稿、来源链接和标签一起入库，下次可以按关键词或标签找回，再接着讨论或编辑。

## 快速开始

使用 Python 3.10 或更新版本，在本地启动工作助手。

```bash
git clone https://github.com/weihuaguo270-ops/work-assistant.git
cd work-assistant
python -m pip install -e ".[service]"
python -m react_agent.server --host 127.0.0.1 --port 8765
```

打开个人知识库，输入测试工号进入工作区。导入本地材料、检索和编辑可以直接体验。 [打开工作区](http://127.0.0.1:8765/ui)

体验网页整理前，在仓库根目录的 `.env` 中设置模型凭据，例如 `DEEPSEEK_API_KEY`，然后重启服务。 [模型配置示例](llm_config.example.json)

## 个人知识库

### 把网页整理成带标签的文档

在**通用会话**里贴一个可访问的公开网页链接。例如，可以让 Agent 把技术文档改写成团队操作手册。

> 请阅读这个网页（贴上链接），整理成一份给新同事看的操作手册。按「适用场景、操作步骤、常见问题」组织，保留原链接，建议 3 个便于检索的标签。先给我看草稿。

草稿会出现在对话中。检查内容和标签后，发送「保存这份草稿到个人库，保留来源链接和标签」。回到文档库，可以搜索手册里的术语，或点选一个主题标签查看同类资料。

同样的流程也适合把一篇变更公告整理成升级清单，或从公开文档提取项目需要的配置步骤。你可以给出自己的标签，或在保存后编辑它们。

### 导入和组织本地资料

- **批量导入。** 可以选择多个文件或整个文件夹。支持 Markdown、纯文本、HTML、JSON 和可提取文本的 PDF。文件夹导入会记录文件的相对路径，同名文件可以按来源区分。
- **搜索和筛选。** 在文档库按关键词搜索标题和正文，并用主题标签缩小范围。也可以让 Agent 在当前工号的资料里查找相关文档。
- **阅读和编辑。** 打开文档即可编辑标题、摘要、正文和标签。工作区保存导入时提取的内容。源文件后续有变化时，可重新导入最新内容。

### 围绕一篇文档继续工作

文档库、正文和 Agent 会话在同一个工作区。打开文档后可以进入它的专属会话，也可以回到通用会话处理一份新资料。再次进入工作区时，可以继续之前的会话。

- **引用原文。** 选中文档里的段落带入对话，让 Agent 针对这段内容解释、提取待办或拟写改稿。
- **看到过程。** 会话依次显示 Agent 的工具活动和流式回答。检索资料和读取页面等动作会随任务变化。
- **更新与恢复。** 在文档会话里明确授权 Agent 更新当前版本。可在版本历史查看之前的内容，并把选中的旧版本恢复成新版本。

## 运行原理

```mermaid
flowchart LR
    URL["公开网页与整理要求"] --> Draft["Agent 整理草稿和标签"]
    Draft --> Save["用户确认入库"]
    Files["本地文件与文件夹"] --> Library["个人文档库"]
    Save --> Library
    Library --> Find["按关键词或标签找回"]
    Find --> Talk["引用正文并继续讨论"]
    Talk --> Revision["授权更新并保存新版本"]
    Revision --> Library
```

FastAPI 提供网页和接口。文档 Agent 复用项目的 ReAct 运行时，按任务调用网页读取、个人库检索和文档写入工具。版本历史保存在 SQLite，会话和偏好按工号保存在本地。 [架构说明](docs/architecture/core-architecture.md)

## 配置

| 配置 | 用途 |
| --- | --- |
| `LLM_PROVIDER` | 指定默认模型提供方 |
| `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` | 对应提供方的凭据 |
| `REACT_AGENT_PERSONAL_KB_DIR` | 指定个人库目录，适合隔离演示和日常资料 |

Docker Compose 可一并启动共享任务服务所用的 PostgreSQL 和 Redis。使用 Agent 时，将所选提供方的凭据传入 API 容器。 [部署与配置](docs/features/deploy.md)

```bash
docker compose up --build
```

## 开发与文档

| 路径 | 内容 |
| --- | --- |
| [src/react_agent/apps/](src/react_agent/apps/) | 个人知识库的业务实现 |
| [src/react_agent/server/](src/react_agent/server/) | HTTP 接口与工作区页面 |
| [tests/](tests/) | 业务、接口和运行时测试 |
| [docs/](docs/) | 部署、架构、项目进展与验收记录 |

work-assistant 目前是可本地部署的工程原型，代码采用 MIT 许可证。 [项目进展](docs/STATUS.md) · [LICENSE](LICENSE)
