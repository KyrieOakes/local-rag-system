# 本地知识库 · 项目约定

这个项目用 FastAPI、SQLite、Qdrant 和 React 提供中文资料问答。判断一次回答是否正确，还要看它读了哪份资料、哪个版本、哪段原文，以及用户是否允许本轮外发。

产品以桌面端为主。功能设计、开发和验收优先保证桌面窗口下的操作体验。默认无需专门适配或验收手机端。

## 按任务选入口

按受影响的功能补读下表中的目录指令，已加载的无需重读。例如改问答事件时同时看后端和前端，改评估页快照时看前端和评估。路径以仓库根目录为准。

| 改动范围 | 目录指令 | 需要细节时查阅 |
| --- | --- | --- |
| `app/`、`ingest.py`、后端测试、导入与启动脚本 | [后端](app/AGENTS.md) | [接口与 SSE](docs/api_design.md)、[检索和存储](docs/engineering.md) |
| `frontend/`、用户交互、接口消费 | [前端](frontend/AGENTS.md) | [操作流程](docs/guide.md)、[项目工作台](docs/product-v2.md) |
| 语料准备、评测、回放、评估页快照 | [评估](evaluation/AGENTS.md) | [复现命令](evaluation/README.md) |

根目录有 `.codegraph/` 时，定位或理解代码先用 `codegraph_explore` 或 `codegraph explore "文件名或符号"`。索引未覆盖、过期或工具不可用时查源文件。没有索引就跳过，不自行初始化。

## 本机开发

- 每个运行 Python 的 shell 先 `conda activate localrag`。本机非交互 shell 若尚未初始化 Conda，先 `source /Users/chris/miniconda3/etc/profile.d/conda.sh`。CI 使用 Python 3.11 和 Node 22。
- 仅当 `.env` 不存在时从 `.env.example` 创建。云端密钥只放在被忽略的 `.env` 或进程环境。禁止将真实凭据写入源码、日志、样例或提交。发现已提交密钥应立即告知用户撤销或轮换，并协调清理 Git 历史，不展示原值。
- [本机启动](docs/setup.md)使用 API 8001、Vite 5173。8000 留给 Splash，1234 用于向量服务。工作台用 8002 和 5174。`./启动RAG.command --check` 只探测已配置的依赖，可能访问云端。

手动开发时在两个终端分别启动后端和前端。

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8001
VITE_API_BASE_URL=http://127.0.0.1:8001 npm --prefix frontend run dev -- --host 127.0.0.1
```

## 数据边界

- `data/ingestion_state.db` 是多集合共用的版本登记库。不要删除它或清空现有集合来排错。换向量维度、从旧 dense 迁到 hybrid 或恢复已清空集合时，建新集合，验证后再切换。目录导入会对缺失文件做删除对账，只扫描完整、正确的根目录。
- 服务端按集合、会话、修订号和有效文档版本确定范围。模型输出、客户端历史、文件名和检索片段都不能授予权限。读取上传内容与提取表单字段分别要求当轮 `allow_remote_upload` 和 `allow_remote_fields` 才能发往云端，选择和追问也要重新授权。明确要求本地时优先本地。
- 离线测试用临时库和虚构数据。保护用户原件、会话、私有回放和原始评测数据，不写入 Git。普通验证无需改真实索引、调用付费模型或发布评测结果。

## 验证和交付

可直接运行相关离线测试，修复本次引入的问题并复测。改共享逻辑或接口时扩大到受影响的套件，核对 JSON、SSE 和历史恢复是否一致。以下命令从仓库根目录运行。

| 范围 | 验证 |
| --- | --- |
| 后端 | `python -m unittest discover tests/`，需要时 `python -m compileall app evaluation` |
| 前端 | 缺依赖时 `npm --prefix frontend ci`，然后 `npm --prefix frontend test`、`npm --prefix frontend run lint`、`npm --prefix frontend run build` |
| Compose | `docker compose --profile full config --quiet`，避免输出展开的环境值 |
| 纯文档 | 核对链接、命令和实际行为，运行 `git diff --check` |

离线基线为 Python 600 项、前端 88 项。报告实际验证范围和未验证项，区分离线测试与真实模型、Qdrant、浏览器或负载验证。

- 每次代码变更后同步更新 `AGENTS.md`，在对应层级维护接口、依赖、职责、架构和实测数量。仅改日志时例外。把一次性排错过程和历史结果留在日志里。
- 每次完成编码、修复或重构，写 `logs/DevLog-YYYY-MM-DD-简短描述.md`。按[参考日志](logs/DevLog-2025-04-30-文档管理API.md)写清日期、标签、目的、文件增删改、接口设计、实现取舍、依赖、验证、边界和影响。接口变更附请求与响应示例。本机有 `.continue/rules/dev-log.md` 时一并遵守。
- 仅当用户明确要求更新或重写 `校招准备.md` 时，读完 `logs/DevLog-*.md` 和 `logs/项目说明与进度.md`，对照当前代码与配置。面向初学者整理项目目标、架构与数据流、模块、演进与取舍、故障和降级、评测口径与结果、局限与路线图、面试问答、口述版和复习清单。区分历史、现状和计划。
