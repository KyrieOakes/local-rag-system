# Local RAG System

**只记得一点线索，也能找回当时的决定。** 把会议记录和项目文档放进本机知识库，用中文提问，回答旁可以打开对应原文。

> 我记得有个银行接口项目，最后是怎么解决的来着？

开启主动澄清后，如果两份项目记录都符合，系统会先问你记得的是**支付超时**还是**对账缓慢**。选定后，只在对应项目中查证。证据不足时会说明原因。

[安装配置](docs/setup.md) · [使用指南](docs/guide.md) · [评测方法](evaluation/README.md) · [体验新版工作台](https://github.com/KyrieOakes/local-rag-system/tree/iteration/product-v2)

## 快速开始

准备好 Python 3.11、Node.js 22、Docker，以及兼容 OpenAI 接口的聊天和向量服务。首次使用请先按[安装指南](docs/setup.md)创建环境、安装依赖并配置模型。

```bash
conda activate localrag
docker compose up -d qdrant
uvicorn app.main:app --host 127.0.0.1 --port 8001
```

另开终端，在仓库根目录启动前端。

```bash
VITE_API_BASE_URL=http://127.0.0.1:8001 npm --prefix frontend run dev -- --host 127.0.0.1
```

打开 [本机页面](http://127.0.0.1:5173/)，上传 PDF、Markdown、DOCX 或纯文本文件，试问一条能从原文核对的问题。

## 试一次模糊找回

这两种演示都需要[事先准备索引](docs/setup.md#演示数据)，仓库不附带会议原文或开发集。启动前先停止上面的两个进程。启动器会打开主动澄清。

| 想体验什么 | 运行命令 | 试着问 |
|---|---|---|
| 中文会议 | `python -m scripts.run_memory_demo` | 之前聊到《流浪地球》，选的什么档期？ |
| 项目澄清 | `python -m scripts.run_memory_demo --projects` | 上面的银行接口问题 |

macOS 可双击 [启动RAG.command](启动RAG.command) 进入会议演示。默认开发服务需要在 `.env` 开启 `ADAPTIVE_CLARIFICATION_ENABLED=true` 并重启，才能体验主动澄清。

## 效果怎么验证

[评估页](http://127.0.0.1:5173/#/evaluation)记录了一次本地模型对照。在 20 道可回答的保留题上，开启追问后，答案和引文同时通过的题数从 **13 道增至 19 道**。新增通过的 6 道都是有脚本反馈的模拟歧义题，不能据此估算真实用户的找回率。

## 技术与数据边界

React 界面连接 FastAPI。SQLite 保存文档版本和对话，Qdrant 支持向量与 BM25 混合检索。适合单机个人使用，扫描件暂不支持 OCR。

**云端模式**可能把问题、相关历史和检索片段发给配置的模型。处理私密资料时，请把聊天和向量服务都设为本机地址。

[系统架构](docs/architecture.md) · [接口文档](docs/api_design.md) · [检索调优与测试](docs/engineering.md) · [开发记录](logs/)
