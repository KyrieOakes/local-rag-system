"""myRAG 初始化、数据库迁移与桌面端本地启动。"""

import argparse
import os
import secrets
from pathlib import Path


def init_env(root: Path) -> None:
    target = root / ".env"
    if target.exists():
        print(".env 已存在，保留原配置。")
        return
    lines = (root / ".env.example").read_text(encoding="utf-8").splitlines()
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as env:
        for line in lines:
            if line.startswith("MYRAG_") and line.endswith("_PASSWORD="):
                line += secrets.token_hex(32)
            print(line, file=env)
    print("已创建本机 .env。请保管好口令，初始化后不要直接更换。")


def main() -> None:
    parser = argparse.ArgumentParser(description="myRAG 本地环境")
    parser.add_argument("command", choices=("init", "migrate", "serve"))
    args = parser.parse_args()
    if args.command == "init":
        init_env(Path(__file__).resolve().parents[1])
    elif args.command == "migrate":
        from backend.app.config import Settings
        from backend.app.database import migrate

        settings = Settings.load()
        migrate(settings)
        print("开发库迁移完成，演示空间已就绪。")
    else:
        import subprocess
        import sys

        import uvicorn
        from fastapi.staticfiles import StaticFiles

        from backend.app.config import ROOT
        from backend.app.main import create_app

        app = create_app()
        app.mount("/", StaticFiles(directory=ROOT / "frontend/dist", html=True))
        worker = subprocess.Popen([sys.executable, "-m", "backend.worker"], cwd=ROOT)
        try:
            uvicorn.run(app, host="127.0.0.1", port=15174, proxy_headers=False, access_log=False)
        finally:
            worker.terminate()
            try:
                worker.wait(timeout=25)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()


if __name__ == "__main__":
    main()
