# 前端 · React 与 Vite

路径相对 `frontend/`。`src/App.jsx` 协调页面和偏好，`src/useChat.js` 管会话与流，`src/api.js` 管请求和事件。改字段时对照[接口文档](../docs/api_design.md)和[后端约定](../app/AGENTS.md)中的相关场景。

## 桌面端优先

- 以桌面窗口为主要开发和验收环境。优先检查鼠标、键盘焦点、快捷键、窗口缩放、侧栏展开与收起，以及受影响的明暗主题和减少动效设置。默认不安排手机端专门适配或验收。用户明确要求时再做移动端专项工作，共享布局变更保留已有基本操作。
- `Composer.jsx` 通过 `GET /rag/models` 的安全选项切换回答模型，刷新后使用启动默认值。问答、上传追问、工作台和服务检查跟随当前选择。按服务端 `remote` 判断外发，切换不继承授权。`Settings.jsx` 和 `serviceHealth.js` 区分未接入、模型缺失、认证失败和超时。回归见 `presentation.test.js` 和 `serviceHealth.test.js`。

## 对话和原文

- `VITE_API_BASE_URL` 指向实际 API。`RAG_API_PORT` 只改 Compose 端口映射。浏览器可读 `VITE_*`，不要放云端密钥。`GET /rag/model` 只展示提供商和模型 ID，仅本地 `local/UD-Q4_K_M` 显示为「本地-Qwen4」，云端保留原 ID。
- 保留中文输入法组合输入、`@rag` 和停止生成。取消或切换会话后，旧流不得覆盖新会话。`streamPresentation.js` 用服务端阶段更新显示进度、警告和失败，保留可选的 `recovery` 事件。
- `sessionStorage` 只保存待澄清或上传问答的会话 ID，按演示模式隔离。恢复时从服务端取详情，客户端历史排除上传轮次。会话列表的 `last_source_group` 和 `awaiting_choice` 只描述已保存的上下文，不展示候选或正文，不据此认定文件仍有效。
- `Composer.jsx` 和 `ClarificationCard.jsx` 发送前说明会外发的文件名、片段或字段。普通上传解读与填表分开授权，确认、追问或恢复后都不沿用上轮同意。上传、加载、恢复不自动总结。
- `src/uploadChat.js` 遇到带日期的日志回顾时，除非用户明确指向刚上传的批次，否则不附加浏览器最近一次上传的编号。由服务端核对有效候选，保留本轮云端提示和选择确认。回归见 `test/uploadChat.test.js`。
- `Thread.jsx` 按 `claim_index` 绑定每段和对应引文。它与 `page` 从 0 开始，不要用文件出现顺序、批次位置或选项号代替。`SourceReader.jsx` 复用现有证据，不重复请求。仅对完整且有引用的字段显示复制操作，流式和旧消息保留普通文本展示。

## 导入和资料库

- `folderUpload.js` 在第一次 `await` 前取得拖放句柄。过滤系统文件和不支持类型，按规范化相对路径去重。`importPlan.js` 按 NFC 检查冲突，分配副本后缀前预留所有原名。
- 按清单顺序每批最多 20 份，顺序提交并保持文件和 `relative_paths` 对齐。逐项展示失败，不自动重试替换或删除。`Library.jsx` 默认沿用服务端上传顺序，批量操作携带文档 ID 和预期版本。
- `UploadLinks.jsx` 只展示一次文件清单。打开原件走已鉴权的 Blob 请求并保留版本核验。`DocumentPreview.jsx` 的 Markdown 禁用原始 HTML 和嵌入图片。

## 工作台和评估页

- 上传、删除后刷新工作台目录。仅当所有引用仍有效且同属一个项目时展示跳转。建议由用户发送。冲突选择绑定当前修订号，草稿保留在标签页内存。
- `#/evaluation` 保留对话与草稿。概览和方法只读汇总，用户进入复盘后才按键请求私有回放。改快照、展示口径或回放时查[评估约定](../evaluation/AGENTS.md)。

## 验证

从仓库根目录可用 `node --test frontend/test/documentTasks.test.js` 验证填表流程。导入冲突看 `importPlan.test.js`，消息阶段看 `streamPresentation.test.js`，阅读和工作台看 `reader.test.js`、`workspace.test.js`。完整检查见[根目录](../AGENTS.md)。

保留原文、用户文字和代码的格式。浏览器产物放在被忽略的 `output/playwright/`。
