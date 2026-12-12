"""Start the loopback-only chat UI with the configured model provider."""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen

FRONTEND_URL = "http://127.0.0.1:5173/"
READY = "http://127.0.0.1:8001/health/ready"


def service_names():
    from app.core.config import settings
    name = "云端-" + settings.cloud_llm_model if settings.llm_provider == "cloud" else "本地模型"
    return (("llm", name), ("embedding", "LM Studio"), ("qdrant", "Qdrant"))


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def running_app(frontend=FRONTEND_URL, ready=READY):
    try:
        with urlopen(frontend, timeout=2) as response:
            if "Local RAG" not in response.read(8192).decode(errors="replace"):
                return False
        try:
            response = urlopen(ready, timeout=8)
        except HTTPError as exc:
            if exc.code != 503:
                return False
            response = exc
        with response:
            dependencies = json.load(response)["dependencies"]
        for name, label in service_names():
            if dependencies[name]["status"] != "ok":
                print(f"提示：请检查 {label} 服务，启动后可直接重试提问。", flush=True)
        return True
    except (OSError, ValueError, TypeError, KeyError):
        return False


def open_page(frontend=FRONTEND_URL):
    print(f"知识库已启动，访问 {frontend}", flush=True)
    if subprocess.run(["open", frontend]).returncode:
        print("浏览器未能自动打开，请点击上方地址。", flush=True)


def start_dependencies():
    """Wake up the user's local apps, without changing models or creating containers."""
    from app.core.config import settings

    local_services = [
        (settings.embedding_base_url, 1234, "LM Studio"),
        (settings.qdrant_url, 6333, "Docker"),
    ]
    if settings.llm_provider == "local":
        local_services.insert(0, (settings.llm_base_url, 8000, "Splash"))
    for endpoint, port, app in local_services:
        address = urlsplit(endpoint)
        if address.hostname not in {"127.0.0.1", "localhost"} or address.port != port:
            continue
        if listening(port):
            continue
        if Path(f"/Applications/{app}.app").exists():
            print(f"正在唤起 {app}…", flush=True)
            subprocess.run(["open", "-g", "-a", app])
        if app == "Docker" and shutil.which("docker"):
            deadline = time.monotonic() + 60
            while not listening(port) and time.monotonic() < deadline:
                try:
                    check = subprocess.run(["docker", "info"], capture_output=True, timeout=4)
                    if check.returncode == 0:
                        subprocess.run(["docker", "start", "local-rag-qdrant"], timeout=20)
                        break
                except subprocess.TimeoutExpired:
                    pass
                time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description="启动中文回忆演示，按 Ctrl+C 退出。")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--workspace", action="store_true", help="用单独端口打开 V2 示例工作台")
    modes.add_argument("--projects", action="store_true", help="用开发集合演示模拟项目澄清")
    modes.add_argument("--meetings", action="store_true", help="使用完整中文会议库")
    parser.add_argument("--open", action="store_true", help="按本机配置启动依赖，就绪后打开浏览器")
    parser.add_argument("--check", action="store_true", help="仅检查本机服务，不启动应用")
    args = parser.parse_args()
    ui_port, api_port = (5174, 8002) if args.workspace else (5173, 8001)
    ui = f"http://127.0.0.1:{ui_port}"
    api = f"http://127.0.0.1:{api_port}"
    pages = (ui + "/", api + "/health/ready") if args.workspace else ()
    root = Path(__file__).resolve().parents[1]
    vite = root / "frontend/node_modules/vite/bin/vite.js"
    if not vite.is_file() or not shutil.which("node"):
        parser.error("需要 Node 和前端依赖。请在 frontend 目录运行 npm ci。")
    if args.check:
        from app.api.health import readiness_check
        status = json.loads(readiness_check().body)
        for key, name in service_names():
            print(name, "正常" if status["dependencies"][key]["status"] == "ok" else "未就绪")
        return 0 if status["status"] == "ready" else 1

    if args.open:
        if listening(ui_port) or listening(api_port):
            if not running_app(*pages):
                parser.error(f"端口 {ui_port} 或 {api_port} 已被占用，请检查已有服务。")
            print("正在复用已经运行的知识库。如需切换数据集，请先停止原来的服务。")
            open_page(*pages[:1])
            return 0
        start_dependencies()
        print("请保留此窗口，按 Ctrl+C 可停止本次启动的前后端。", flush=True)
    collection = "memory_eval_zh_dev_v1" if args.projects else "memory_zh_v1"
    if args.workspace:
        collection = "workspace_zh_v2"
    from app.core.config import settings
    env = dict(os.environ, QDRANT_COLLECTION=collection, LLM_PROVIDER=settings.llm_provider,
               MEMORY_RECOVERY_ENABLED="true", ADAPTIVE_CLARIFICATION_ENABLED="true",
               RETRIEVAL_INDEX_SCHEMA="hybrid", RETRIEVAL_MODE="hybrid",
               EVIDENCE_OUTPUT_TOKENS=os.getenv("EVIDENCE_OUTPUT_TOKENS", "1536"),
               CONVERSATION_DB_PATH=f"data/{collection}_demo.db")
    (root / "data").mkdir(exist_ok=True)
    print("回答模型", service_names()[0][1], flush=True)
    print(f"当前集合 {collection}，演示会话保存在 {env['CONVERSATION_DB_PATH']}", flush=True)
    if args.workspace:
        env["CORS_ORIGINS"] = json.dumps([ui, f"http://localhost:{ui_port}"])
        print("正在检查虚构项目示例，首次启动需要建立独立索引…", flush=True)
        subprocess.run([sys.executable, "ingest.py", "--input_dir", "examples/workspace",
                        "--collection_name", collection], cwd=root, env=env, check=True)
    processes = []
    try:
        processes.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(api_port)],
            env=env, cwd=root))
        processes.append(subprocess.Popen(
            ["node", str(vite), "--host", "127.0.0.1", "--port", str(ui_port), "--strictPort"],
            env=dict(os.environ, VITE_API_BASE_URL=api,
                     VITE_WORKSPACE_DEMO="true" if args.workspace else "false",
                     VITE_MEMORY_PROJECTS="true" if args.projects else "false"), cwd=root/"frontend"))
        deadline = time.monotonic() + 90
        pending = args.open
        while all(proc.poll() is None for proc in processes):
            if pending and running_app(*pages):
                open_page(*pages[:1])
                pending = False
            elif pending and time.monotonic() > deadline:
                print("等待本机服务超时，请检查上方日志。", file=sys.stderr)
                return 1
            time.sleep(0.5)
        return next((p.returncode for p in processes if p.returncode), 0)
    except KeyboardInterrupt:
        return 0
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.terminate()
        for proc in processes:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    raise SystemExit(main())
