# Local RAG Frontend

React 19 + Vite 提供中文知识库问答，支持以下操作。

- 输入线索，从候选中选择或补充信息。点击「查看原文」核对引用，点击多条结论旁的「原文」直达对应片段。
- 桌面端居中阅读，窄屏从底部打开。可用左右方向键切换引用，按 Esc 返回。逐字匹配的引文会高亮，可单独复制。
- 智能或始终检索、停止生成、复制回答、查看处理过程和耗时。
- 通过 ⌘K 搜索对话标题，⌘⇧O 新建对话。非 Mac 设备用 Ctrl 代替 ⌘。
- 在「我的文档」中点击文件名或「阅读」打开当前原件，关闭后保留搜索和列表位置。Markdown 可切换排版和源码，支持表格、任务列表、会议发言跳转。不会自动加载图片或执行原始 HTML。超过 50 万字符的 Markdown 显示源码。
- PDF 默认使用浏览器阅读器。没有阅读器时优先打开文字版。扫描件如无文字层，可查看原版或下载。DOCX 预览为提取的文字，TXT 保留原格式。点击「下载原件」可保存源文件。
- 拖放、选择文件或文件夹，核对接收和忽略列表，按文档 ID 删除前二次确认。
- 点击模型名查看服务状态并选择外观。桌面侧栏可收起，窄屏使用抽屉导航。

## 启动

```bash
npm ci
cp .env.example .env
npm run dev
```

默认地址为 `http://127.0.0.1:5173`。使用本机 Splash 时，8000 端口由模型占用，前端需连接 8001 上的 FastAPI。项目根目录的 `启动RAG.command` 会配置本地演示端口。

```dotenv
VITE_API_BASE_URL=http://127.0.0.1:8001
VITE_API_KEY=
```

只有后端设置了 `APP_API_KEY` 时才填写 `VITE_API_KEY`。Vite 环境变量会进入浏览器 bundle，因此这里的 key 只适合本地/可信内网的简单共享口令。

## 验证

```bash
npm test
npm run lint
npm run build
```

## SSE 客户端契约

`src/api.js` 使用 `fetch` 和 `ReadableStream` 解析：

```text
routing → (status | recovery | clarification | token)* → sources → done
```

错误：

```text
[routing] → [status*] → error → done
```

每个 `data:` 都是 JSON；token 也是 JSON 字符串。解析器把 `currentEvent` 保留在多次 `reader.read()` 之间，以处理 event/data 被网络 chunk 拆开的情况。

`queryRagStream` 接受 `AbortSignal`，输入区在生成期间会切换为停止按钮。后端在请求取消或生成失败时不会保存半截回答。

## 代码结构

```text
src/App.jsx           布局、面板、快捷键和外观
src/evaluation/       评估概览、同题回放、评测方法和脱敏汇总
src/useChat.js        会话切换、流式消息和待澄清会话恢复
src/components/       导航、输入、回答、证据、文档和设置
src/presentation.js   模型名、日期分组和对话展示
src/api.js            Axios JSON API 和可取消的 fetch SSE 客户端
src/App.css           主题、响应式布局和组件样式
src/index.css         基础样式和系统字体
```

页面打开和切回窗口时读取 `GET /rag/model`。本地 `local/UD-Q4_K_M` 在本项目中显示为「本地-Qwen4」。云端名称来自后端配置。切换检索方式不会改变模型。

## 评估页

从侧边栏「评估」进入 `#/evaluation`。页面懒加载，隐藏聊天区时保留输入和会话。上方可切换概览、逐题复盘、评测方法，默认显示保留集。评测标题中的模型来自固定快照，左下角显示实时对话模型。

概览和方法使用 `src/evaluation/snapshot.json`，仅有汇总。进入复盘才请求 `GET /evaluation/replays/{key}`，沿用 API 地址和密钥。若本机缺少匹配的文件，可继续查看汇总和方法，恢复文件后点「重试」。[生成流程](../evaluation/README.md#评估页导出)需要在仓库根目录执行。请勿将原文、题目或逐题答案复制进前端目录。

## 容器

```bash
docker build \
  --build-arg VITE_API_BASE_URL=http://127.0.0.1:8000 \
  -t local-rag-frontend .
```

仓库根目录也可运行：

```bash
docker compose --profile full up --build -d
```

镜像使用多阶段构建，最终由 Nginx 提供静态文件和 SPA fallback。
