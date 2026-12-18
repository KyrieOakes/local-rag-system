# Local RAG System · myRAG

**V3.0.0 重构版** · [使用指南](使用指南.md) · [系统流程图](项目流程图.html) · [评测说明](evaluation/README.md) · [开发约定](AGENTS.md)

myRAG 是一个在本机运行的中文文档问答工作区。上传会议纪要、开发日志或扫描件后，可以按日期回顾工作，跨文件查找事实，连续追问，并从回答中的引用打开对应版本的原文。

`main` 从 V3 开始使用独立的提交历史。旧版代码与历史保留在 [V2.0.0 归档分支](https://github.com/KyrieOakes/local-rag-system/tree/V2.0.0)。V3 使用单独的配置、数据库和文件目录，安装时请使用新的工作目录。

## 从问题回到原文

| 场景 | 系统如何处理 |
| --- | --- |
| 记不清文件名 | 在授权范围内结合 BM25 和本机向量检索，用 RRF 融合候选，按需启用精排 |
| 回顾多份资料 | 先列出范围，再分批阅读和归纳，分别展示命中、已读、支持和失败数 |
| 核实回答 | 点引用可查看原文件、版本、页码或段落，核对高亮原句。证据不充分时显示缺口 |
| 继续追问 | 在输入框内切换 DeepSeek 或本机 Qwen4。最近 4 轮在同一会话内滚动继承，可自动或手动压缩 |
| 检查模型用量 | 上下文圆环显示单次请求峰值，用量页按模型累计调用并可导出 CSV |

支持 Markdown、TXT、DOCX、PDF、PNG 和 JPEG。文本提取、按需 OCR、原件存储和向量化都在本机完成。低质量或可疑原件需要复核。默认回答模型为 DeepSeek，选择云端模型后，问题、近期对话线索和必要证据可能发往所选服务。若要求全部在本机处理，请选择 Qwen4，关闭云端精排。

> 当前提供演示身份切换，适合本机开发和虚构资料验证。请勿将服务暴露到公网，也不要使用敏感资料进行试用。

## 快速开始

以下步骤适用于 macOS。请准备 Miniconda、Node.js 22.13+ 的 22.x 版本或 24+、npm、Make 和运行中的 Docker Desktop。默认 Miniconda 位于 `$HOME/miniconda3`。

```bash
git clone https://github.com/KyrieOakes/local-rag-system.git myrag-v3
cd myrag-v3
source "$HOME/miniconda3/etc/profile.d/conda.sh"
# 已有 localrag 环境可跳过创建
conda create -n localrag python=3.11
conda activate localrag
make setup
python -m backend.manage init
```

初始化命令按 [.env.example](.env.example) 创建本地 `.env`，自动生成数据库口令，并保留已有配置。真实密钥只填在本机 `.env` 中。

| 服务 | 准备工作 |
| --- | --- |
| 文档与查询向量 | 在 LM Studio 加载 `text-embedding-qwen3-embedding-4b`，启动 `127.0.0.1:1234`，输出 2560 维。不可用时仍可使用关键词检索 |
| DeepSeek 官网 | 在 `.env` 的 `LLM_1_API_KEY` 填写自己的密钥，实际调用可能产生费用 |
| 本机 Qwen4 | 启动本机 Splash 的 Anthropic Messages 接口 `127.0.0.1:8000/v1/messages`，模型标识为 `local/UD-Q4_K_M`。只使用本机模型时可将 `LLM_DEFAULT_ID` 设为 `2` |

运行 `make start`，或在 Mac 上双击 [启动myRAG.command](启动myRAG.command)。打开 [本机工作区](http://127.0.0.1:15174/)。更改配置后重启 API 和 Worker。详细步骤见[启动与模型配置](使用指南.md#配置与用量)。

### 试一次带引用的问答

1. 上传仓库中的[虚构 Word 验收纪要](evaluation/parse/fixtures/PARSE-08.docx)，等待处理完成。
2. 在输入框下方选择回答模型，输入「工单 QH-052 待补发几台？」。
3. 点击回答中的引用，核对原文第 4 段截图中的「待补发 5 台」。更多例子见[办公原件示例](使用指南.md#先试一份办公原件)。

## 项目结构

| 路径 | 内容 |
| --- | --- |
| [frontend](frontend/) | React 和 TypeScript 桌面工作区、原文阅读与模型用量 |
| [backend](backend/) | FastAPI、Worker、LangGraph 问答流程、模型适配与 PostgreSQL 迁移 |
| [local_rerank](local_rerank/) | 可选的本机精排服务 |
| [tests](tests/) 和 [evaluation](evaluation/) | 隔离回归、虚构夹具和评测工具 |
| [项目设计](项目设计/) | [开发计划](项目设计/企业会议与文档知识库-开发文档-v1.0.md#delivery)、[分批阅读](项目设计/M7.5-Core-智能阅读与自然回答.md)与[上下文管理](项目设计/M7.6-上下文管理与滚动摘要.md) |

## 开发与验证

```bash
make offline      # 冻结清单、离线 Python 与前端测试
make check        # 需 Docker，使用隔离测试库和模拟模型
make build        # TypeScript 检查与生产构建
```

真实模型专项与常规回归分开运行。执行前请阅读[评测说明](evaluation/README.md)和[费用口径](evaluation/模型用量与成本.md)。项目不分发密钥、用户原件、数据库、模型权重、外部评测原件或运行报告。历史开发记录中提到的 `reports/` 和 `output/` 是本地路径。

[交接记录](HANDOFF.md) · [开发日志](Logs/) · [提交与数据边界](AGENTS.md)
