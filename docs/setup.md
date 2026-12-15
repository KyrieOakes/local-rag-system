# 安装与运行

[返回首页](../README.md) · [使用指南](guide.md) · [检索调优与测试](engineering.md)

从仓库根目录执行命令。准备 Python 3.11、Conda、Node.js 22 和 Docker Compose。聊天与向量化都使用兼容 OpenAI 的接口，可由不同服务提供。

## 首次安装

已有 `localrag` 环境时跳过第一条命令。复制模板时保留现有配置。

```bash
conda create -n localrag python=3.11 -y
conda activate localrag
python -m pip install -r requirements.txt
npm --prefix frontend ci
test -f .env || cp .env.example .env
docker compose up -d qdrant
```

## 配置模型

在根目录的 `.env` 填写服务实际提供的模型 ID。下面搭配本机 Splash 和 LM Studio，接口分别用 8000 和 1234 端口。若服务要求认证，在本机配置对应密钥。

```dotenv
LLM_PROVIDER=local
LLM_BASE_URL=http://127.0.0.1:8000/v1
LLM_MODEL=local/UD-Q4_K_M
EMBEDDING_BASE_URL=http://127.0.0.1:1234/v1
EMBEDDING_MODEL=text-embedding-qwen3-embedding-4b
QDRANT_URL=http://127.0.0.1:6333
QDRANT_COLLECTION=local_rag_docs
MEMORY_RECOVERY_ENABLED=true
ADAPTIVE_CLARIFICATION_ENABLED=true
```

首次搭建可以使用模板中的 dense 索引。已有集合的向量模型、维度和索引结构需要与写入时一致。只换聊天模型无需重新计算向量。修改 `.env` 后重启后端。配置好两套服务后，输入框可直接[切换回答模型](guide.md#界面操作)，无需修改文件或重启。`LLM_PROVIDER` 决定页面初始选择、启动器和后台摘要的默认服务。

### 云端生成与本地检索

工作台快照使用 DeepSeek。已有云端配置时，只需在项目根目录的 `.env` 设置 `LLM_PROVIDER=cloud`，保留本机向量配置和 Qdrant，重启正在运行的后端。单独换聊天模型无需重建索引。首次配置需在本机的 `.env` 或进程环境单独提供 `CLOUD_LLM_API_KEY`，密钥不能放进前端或版本库。

```dotenv
LLM_PROVIDER=cloud
CLOUD_LLM_BASE_URL=https://api.deepseek.com
CLOUD_LLM_MODEL=deepseek-v4-flash
CLOUD_MEMORY_WORKER_ENABLED=false
```

使用 `./启动RAG工作台.command --check` 检查服务连通性，再用虚构项目提问验证生成。普通对话可能将问题、相关历史及检索片段发送到云端。原文阅读和关闭 AI 的简报可以在本机完成。

## 用示例项目快速试用

```bash
python -m scripts.run_memory_demo --workspace
```

打开 [工作台](http://127.0.0.1:5174/)，对应 API 端口为 8002。首次将 [8 份虚构资料](../examples/workspace) 写入 `workspace_zh_v2`，之后按版本增量检查。启动器指定混合检索和独立会话库。macOS 可双击 [启动RAG工作台.command](../启动RAG工作台.command)。[演示流程](product-v2.md)给出了可以提问的具体例子。

## 使用自己的文件

第一个终端运行后端。使用 8001 端口可以让出 Splash 默认使用的 8000 端口。

```bash
conda activate localrag
uvicorn app.main:app --host 127.0.0.1 --port 8001
```

第二个终端运行前端。

```bash
VITE_API_BASE_URL=http://127.0.0.1:8001 npm --prefix frontend run dev -- --host 127.0.0.1
```

打开 [本机页面](http://127.0.0.1:5173/)，通过「上传文档」导入 PDF、TXT、MD、Markdown 或 DOCX。也可以将 `VITE_API_BASE_URL` 写入 `frontend/.env`，在前端目录运行 `npm run dev -- --host 127.0.0.1`。Windows PowerShell 可使用这种文件配置方式。

如需定期从同一目录更新文件，在同一个配置环境下运行以下命令，替换目录和集合名。

```bash
python ingest.py --input_dir ./my_documents --collection_name local_rag_docs --batch_size 32
```

**请使用完整的扫描目录。** 后续扫描会按当前集合和根目录清理已消失的文件。请分开存放日常资料与实验数据。多个集合共享 `data/ingestion_state.db`，删除该文件会影响版本核验。

## 演示数据

会议和开发集演示与上面的手动服务都用端口 5173 和 8001。请先停止占用这两个端口的进程。以下命令各选一个。

| 用途 | 准备方法 | 启动命令 |
|---|---|---|
| 22 场中文会议 | 按 [VCSum 说明](../evaluation/README.md#vcsum)下载、转换、校验并导入 `memory_zh_v1` | `python -m scripts.run_memory_demo` |
| 含模拟项目的开发集 | 按[多轮回忆评估](../evaluation/README.md#多轮回忆评估)准备授权原文与标注，再建立 `memory_eval_zh_dev_v1` | `python -m scripts.run_memory_demo --projects` |

演示集合采用混合索引。复现实验时只导入约定的原文目录，保留标注与结果在索引之外。启动后打开 [本机页面](http://127.0.0.1:5173/)，结束时在终端按 Ctrl+C。

### macOS 双击启动

在 Finder 双击项目根目录的 [启动RAG.command](../启动RAG.command)。启动器会激活 `localrag` 环境，启动 22 场中文会议模式，并在前后端可访问后打开浏览器。保留启动窗口，按 Ctrl+C 可结束本次启动的前后端。再次双击会打开已经运行的页面，不会切换现有服务的数据集。

本机端口离线时会尝试唤起已安装的 LM Studio 和 Docker Desktop，以及已有的 Qdrant 容器。只有 local 模式会尝试唤起 Splash。会议版需要已有索引。独立工作台会在首次启动时为示例文件建立单独的索引。

从项目目录运行 `./启动RAG.command --check` 可只检查依赖。停止原服务后运行 `./启动RAG.command --projects` 可改用含模拟项目的开发集合。

## 启动排查

- `curl http://127.0.0.1:8001/health` 检查进程是否存活。用 `/health/ready` 进一步检查 Qdrant、聊天和向量服务。工作台使用对应的 API 端口。
- 就绪检查返回 503 时，核对模型是否加载、服务 URL、模型 ID 以及 Qdrant 容器。单独查看进程存活无法判断文档是否已入库。
- 如果页面请求了错误的端口，检查 `frontend/.env` 或命令中的 `VITE_API_BASE_URL`。开发服务器需要重新启动。
- 本项目面向单机个人使用。云端模式可能发送相关对话和资料片段。请保管好本地配置，避免向浏览器传递模型密钥。

## Docker 部署

也可以让 Compose 启动 Qdrant、后端和前端。先完成根目录 `.env` 配置。若本机聊天服务占用 8000，请配置 `RAG_API_PORT=8001` 和对应的 `VITE_API_BASE_URL`。

```bash
docker compose --profile full up --build -d
```

容器用 `host.docker.internal` 访问宿主机模型，可设置 `DOCKER_LLM_BASE_URL` 与 `DOCKER_EMBEDDING_BASE_URL`。配置文件和详细端口见 [Compose 文件](../docker-compose.yml)。数据卷和 SQLite 适合单节点。

### 可选 API Key

在后端 `.env` 配置：

```dotenv
APP_API_KEY=replace-with-a-random-secret
```

除 `/`、`/health` 和不带 `provider` 的 `/health/ready` 外，请求需要：

```http
X-API-Key: replace-with-a-random-secret
```

前端对应设置 `VITE_API_KEY`。注意：Vite 变量会编译进浏览器产物，因此它只能作为简单的本地/内网共享口令，不能作为真正的用户密钥管理方案。

使用 `docker compose --profile full` 时，在仓库根目录的 `.env` 中同时设置 `APP_API_KEY` 和相同的 `VITE_API_KEY`；后者会作为 build arg 写入浏览器 bundle。单独运行 Vite 时，则在 `frontend/.env` 中设置 `VITE_API_KEY`。
