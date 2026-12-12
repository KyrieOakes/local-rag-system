# Local RAG System

[V1 · 模糊回忆与主动澄清](https://github.com/KyrieOakes/local-rag-system/tree/v1.0.0) → [V2 · 文档任务与项目工作台](https://github.com/KyrieOakes/local-rag-system/tree/v2.0.0) · [版本变化](logs/DevLog-2026-12-13-V2版本合并.md) · [代码对比](https://github.com/KyrieOakes/local-rag-system/compare/v1.0.0...v2.0.0)

**只记得一点线索，也能找回当时的决定。** 把会议记录和项目文档放进本机知识库，用中文提问，回答旁可以打开对应原文。

> 我记得有个银行接口项目，最后是怎么解决的来着？

开启主动澄清后，如果两份项目记录都符合，系统会先问你记得的是**支付超时**还是**对账缓慢**。选定后，只在对应项目中查证。证据不足时会说明原因。

问“之前传的简历里有哪些信息能填网申？”时，系统会按栏目整理可复制的内容。追问“只看教育经历”或“全部详细信息”，仍然核对同一版原件。

[两分钟演示](docs/product-v2.md) · [安装配置](docs/setup.md) · [使用指南](docs/guide.md) · [评测方法](evaluation/README.md)

## 快速开始

需要 Python 3.11、Node.js 22、Docker，以及聊天和向量服务。首次使用请先按[安装指南](docs/setup.md)创建环境、配置模型并安装依赖。

```bash
conda activate localrag
docker compose up -d qdrant
python -m scripts.run_memory_demo --workspace
```

打开 [项目工作台](http://127.0.0.1:5174/)，试问上面的银行接口问题。启动器会为 [3 个虚构项目](examples/workspace) 建立独立索引。macOS 也可双击 [启动RAG工作台.command](启动RAG工作台.command)。

## 再试两件事

- **回顾最近的资料**　上传几篇开发日志，问“最近这几篇开发日志分别写了什么？”再问“那篇讲上传的开发日志写了啥？”有多个匹配时，点标题或回复“第二个”。点「原文」查看每条摘要的出处。
- **准备交接**　在「工作台」打开一个项目，沿时间线核对日期、分歧和待办，选取要点，导出 Markdown 简报。

已有中文会议索引时，可用 [启动RAG.command](启动RAG.command) 打开[会议库](http://127.0.0.1:5173/)。两套演示的索引和会话分开保存。

## 效果怎么验证

[评估页](http://127.0.0.1:5173/#/evaluation)记录了一次本地模型对照。在 20 道可回答的保留题上，开启追问后，答案和引文同时通过的题数从 **13 道增至 19 道**。新增通过的 6 道都是有脚本反馈的模拟歧义题，不能据此估算真实用户的找回率。

[工作台验收](http://127.0.0.1:5174/#/evaluation)单独检查 22 个场景，覆盖项目选择、原文核对与简报等操作。[查看复跑方法](evaluation/README.md#工作台-v2-场景验收)

## 技术与数据边界

React 界面连接 FastAPI。SQLite 保存文档版本和对话，Qdrant 支持向量与 BM25 混合检索。适合单机个人使用，扫描件暂不支持 OCR。

**云端模式**可能把问题、相关历史和检索片段发给配置的模型。填表默认在本机整理，云端解读需要逐轮勾选。处理私密资料时，请把聊天和向量服务都设为本机地址。

[系统架构](docs/architecture.md) · [接口文档](docs/api_design.md) · [检索调优与测试](docs/engineering.md) · [开发记录](logs/)
