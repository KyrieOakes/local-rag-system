# 2026-12-12　macOS 双击启动

标签　macOS、Conda、Vite、FastAPI

## 目的与文件
新增可执行的 启动RAG.command 和 tests/test_quick_launch.py。修改 scripts/run_memory_demo.py、README.md、AGENTS.md。Finder 双击后从脚本所在目录启动，避免用户手动激活环境和分别开两个终端。未移除源文件。

## 启动流程
补齐常用 PATH 并加载 localrag。双击使用 memory_zh_v1，--projects 选择开发库，--check 在不启动服务的前提下检查本地依赖。--open 校验已有的首页与就绪接口，避免重复启动。初次启动等待前后端可访问再调用 macOS open，失败在终端留下中文提示。Ctrl+C 仅回收本次创建的前后端。

## 依赖与影响
沿用现有 Python、Node、FastAPI、Vite 和 Qdrant。检查配置的本地端口，必要时尝试唤起已安装的 Splash、LM Studio、Docker 和现有容器 local-rag-qdrant。不会新建容器、切换模型或改写 .env。后端 API、前端应用、数据库及向量索引结构均未改动。就绪轮询限于启动过程。

## 验证与边界
bash -n 通过，精简环境从 /private/tmp 运行 --check，三项依赖正常。已有实例复用通过。停止之前启动的项目演示后执行无参数入口，真实会议库正常启动，浏览器自动打开，/health/ready 返回 ready。python -m unittest discover tests/ 共 261 项通过。python -m scripts.verify_vcsum --live 核对 2857 个点、6 次分组探测、10 条标注，无缺失。
未强制关闭用户的模型应用或 Docker 来测试系统重启场景。唤起应用后有时仍需在应用内打开服务。端口被其他应用占用时提示检查，不强制结束进程。后续可根据用户需要加入图形化模式选择。
