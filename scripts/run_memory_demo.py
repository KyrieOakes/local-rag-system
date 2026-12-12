"""Start a loopback-only local chat demo using existing indexes and local model services."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser(description="启动中文回忆演示，按 Ctrl+C 退出。")
    parser.add_argument("--projects", action="store_true", help="用开发集合演示模拟项目澄清")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    vite = root / "frontend/node_modules/vite/bin/vite.js"
    if not vite.is_file() or not shutil.which("node"):
        parser.error("需要 Node 和前端依赖。请在 frontend 目录运行 npm ci。")
    collection = "memory_eval_zh_dev_v1" if args.projects else "memory_zh_v1"
    env = dict(os.environ, QDRANT_COLLECTION=collection, LLM_PROVIDER="local",
               MEMORY_RECOVERY_ENABLED="true", ADAPTIVE_CLARIFICATION_ENABLED="true",
               RETRIEVAL_INDEX_SCHEMA="hybrid", RETRIEVAL_MODE="hybrid",
               EVIDENCE_OUTPUT_TOKENS=os.getenv("EVIDENCE_OUTPUT_TOKENS", "1536"),
               CONVERSATION_DB_PATH=f"data/{collection}_demo.db")
    (root / "data").mkdir(exist_ok=True)
    print(f"当前集合 {collection}，演示会话保存在 {env['CONVERSATION_DB_PATH']}", flush=True)
    processes = []
    try:
        processes.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001"],
            env=env, cwd=root))
        processes.append(subprocess.Popen(
            ["node", str(vite), "--host", "127.0.0.1", "--port", "5173", "--strictPort"],
            env=dict(os.environ, VITE_API_BASE_URL="http://127.0.0.1:8001",
                     VITE_MEMORY_PROJECTS="true" if args.projects else "false"), cwd=root/"frontend"))
        while all(proc.poll() is None for proc in processes):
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
