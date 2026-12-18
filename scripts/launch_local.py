"""macOS 双击入口。复用 make 的迁移、构建和 backend.manage 的进程托管。"""

import argparse
import ast
import fcntl
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / ".local" / "launcher"
WEB = ROOT / "frontend/dist"
HOST, PORT = "127.0.0.1", 15174
ADDRESS = f"http://{HOST}:{PORT}/"
STYLE = {
    "ok": ("✓", "1;32"),
    "warn": ("!", "1;33"),
    "error": ("×", "1;31"),
    "wait": ("›", "1;36"),
    "note": ("·", "2;37"),
}


class StartupError(Exception):
    pass


def color(text, code):
    if not sys.stdout.isatty() or "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
        return text
    return f"\033[{code}m{text}\033[0m"


def show(kind, message):
    icon, code = STYLE[kind]
    print("    " + color(icon, code) + "  " + message, flush=True)


def section(number, label):
    print("\n  " + color(f"{number:02d}", "1;36") + "  " + color(label, "1"), flush=True)


def version():
    """从应用声明读取版本，无需启动 API 或读取密钥。"""
    tree = ast.parse((ROOT / "backend/app/main.py").read_text(encoding="utf-8"))
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and getattr(call.func, "id", None) == "FastAPI":
            for kw in call.keywords:
                if kw.arg == "version" and isinstance(kw.value, ast.Constant):
                    return kw.value.value
    raise StartupError("无法从 backend/app/main.py 确认项目版本。")


def capture(*args, timeout=5):
    try:
        result = subprocess.run(
            args,
            check=False,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(0.6)
        return sock.connect_ex((HOST, port)) == 0


def get(port, path):
    conn = HTTPConnection(HOST, port, timeout=2)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.read(2_000_000) if response.status == 200 else b""
    except (OSError, HTTPException):
        return b""
    finally:
        conn.close()


def get_json(port, path):
    try:
        data = json.loads(get(port, path))
        return data if isinstance(data, dict) else {}
    except (ValueError, RecursionError):
        return {}


def running_version():
    if not listening(PORT):
        return None
    info = get_json(PORT, "/openapi.json").get("info")
    if isinstance(info, dict) and info.get("title") == "myRAG · 本地资料库":
        ver = info.get("version")
        if isinstance(ver, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", ver):
            return ver
    raise StartupError(f"{PORT} 端口被占用，无法确认是 myRAG。请检查占用者，稍后重试。")


def ready(expected):
    data = get_json(PORT, "/api/v1/health/ready")
    return (
        data.get("status") == "ok"
        and data.get("database") is True
        and data.get("storage") is True
        and isinstance(data.get("worker"), dict)
        and data["worker"].get("online") is True
        and running_version() == expected
        and b'id="root"' in get(PORT, "/")
    )


def owner_pid():
    """不信任 PID 文件或网页名称。只允许停止同一用户同一项目的标准入口。"""
    msg = "无法确认服务归属。请在原来的启动终端按 Control+C 停止服务。"
    pid = capture("/usr/sbin/lsof", "-nP", "-a", f"-iTCP:{PORT}", "-sTCP:LISTEN", "-t")
    if not pid or not pid.isdecimal() or int(pid) <= 1:
        raise StartupError(msg)
    uid = capture("/bin/ps", "-p", pid, "-o", "uid=")
    command = capture("/bin/ps", "-ww", "-p", pid, "-o", "command=") or ""
    cwd = capture("/usr/sbin/lsof", "-a", "-p", pid, "-d", "cwd", "-Fn") or ""
    suffix = " -m backend.manage serve"
    if (
        uid != str(os.getuid())
        or not command.endswith(suffix)
        or Path(command.removesuffix(suffix)).resolve() != Path(sys.executable).resolve()
        or f"n{ROOT}" not in cwd.splitlines()
    ):
        raise StartupError(msg)
    return int(pid)


def wait_until(check, seconds, interval=0.4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(interval)
    return False


def stop(pid):
    if owner_pid() != pid:
        raise StartupError("监听进程已更换，请重新检查。")
    show("wait", "正在关闭本项目的 API 与 Worker…")
    os.kill(pid, signal.SIGINT)

    def exited():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    if not wait_until(exited, 40) or listening(PORT):
        raise StartupError("服务仍在退出或端口已被占用，请检查后再启动。")
    show("ok", "服务已停，保留数据库、原件与模型服务。")


def ensure_embedding(model, *, check):
    def models():
        rows = get_json(1234, "/api/v0/models").get("data", [])
        return (
            [
                r
                for r in rows
                if isinstance(r, dict) and r.get("type") == "embeddings" and r.get("id") == model
            ]
            if isinstance(rows, list)
            else []
        )

    if not check and shutil.which("lms") and not listening(1234):
        show("wait", "正在启动 LM Studio 的本机向量服务…")
        capture("lms", "server", "start", "--port", "1234", "--bind", HOST, timeout=40)
    matches = models()
    if any(r.get("state") == "loaded" for r in matches):
        return True
    if not check and matches and shutil.which("lms"):
        show("wait", "正在加载已安装的 Qwen3 Embedding 4B…")
        capture("lms", "load", model, "--identifier", model, "--yes", timeout=90)
        return any(r.get("state") == "loaded" for r in models())
    return False


def environment(check):
    section(1, "运行环境")
    if Path(sys.prefix).name != "localrag":
        raise StartupError("请从根目录双击启动myRAG.command，以使用 localrag。")
    for tool in ("docker", "node", "npm", "make"):
        if not shutil.which(tool):
            raise StartupError(f"没有找到 {tool}，请按 README 完成安装。")
    if not (ROOT / "frontend/node_modules/.bin/vite").is_file() or any(
        find_spec(pkg) is None
        for pkg in ("fastapi", "uvicorn", "psycopg", "langgraph", "rapidocr", "dotenv", "httpx")
    ):
        raise StartupError("依赖不完整，请先在项目根目录运行 make setup。")
    node = capture("node", "--version") or ""
    match = re.fullmatch(r"v(\d+)\.(\d+)\.\d+", node)
    if not match or not (int(match[1]) >= 24 or int(match[1]) == 22 and int(match[2]) >= 13):
        raise StartupError("请安装 Node.js 22.13 以上的 22.x 或 24 及以上版本。")
    show("ok", f"localrag  ·  Python {sys.version.split()[0]}  ·  Node.js {node}")

    def docker_ready():
        return bool(capture("docker", "info", "--format", "{{.ServerVersion}}"))

    if not docker_ready():
        if check:
            raise StartupError("Docker 未就绪，双击启动时会尝试打开 Docker Desktop。")
        show("wait", "正在打开 Docker Desktop，请稍候…")
        capture("/usr/bin/open", "-gja", "Docker")
        if not wait_until(docker_ready, 90, 2):
            raise StartupError("Docker 尚未就绪，请打开 Docker Desktop 后重试。")
    if not capture("docker", "compose", "version", "--short"):
        raise StartupError("未检测到 Docker Compose，请检查 Docker Desktop。")
    show("ok", "Docker Desktop  ·  Compose 已就绪")

    section(2, "模型服务")
    from backend.app.models import LOCAL_MODEL, load_model_registry

    registry = load_model_registry()
    configured = any(
        m["id"] == registry["default_id"] and m["configured"] for m in registry["models"]
    )
    if configured:
        show("ok", "回答模型    默认编号 " + registry["default_id"] + " 已配置")
    else:
        show("warn", "回答模型    请在 .env 配置默认模型，当前仅检索与摘录。")
    if ensure_embedding(LOCAL_MODEL, check=check):
        show("ok", "本机向量    Qwen3 Embedding 4B  ·  2560 维")
    else:
        show("warn", "本机向量    未确认就绪，仍可使用 BM25 检索")
        show("note", f"请在 LM Studio 加载 {LOCAL_MODEL} 并监听 1234")
    show("note", "精排        默认关闭  ·  可选本机或云端")


@contextmanager
def exclusive():
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (RUNTIME / "start.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StartupError("另一个窗口正在启动或停止 myRAG，请稍候。") from None
        yield


def worker_alive(pid):
    # 避免刚退出的旧 Worker 心跳在 20 秒内被当成新版已就绪。
    return bool(capture("/usr/bin/pgrep", "-P", str(pid), "-f", r" -m backend\.worker$"))


def prepare(staged):
    if WEB.is_symlink():
        raise StartupError("frontend/dist 是软链接，请先核对网页目录。")
    steps = [
        (
            ["npm", "--prefix", "frontend", "run", "build", "--", "--outDir", str(staged)],
            "桌面网页",
        ),
        (["make", "migrate"], "PostgreSQL 与 pgvector"),
    ]
    with (RUNTIME / "build.log").open("w") as log:
        for command, label in steps:
            show("wait", f"正在准备 {label}…")
            start = time.monotonic()
            with subprocess.Popen(
                command,
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            ) as task:
                try:
                    code = task.wait(timeout=300)
                except (KeyboardInterrupt, subprocess.TimeoutExpired):
                    os.killpg(task.pid, signal.SIGTERM)
                    raise
            if code:
                raise StartupError(f"{label} 准备失败。请查看 .local/launcher/build.log")
            show("ok", f"{label}  ·  已就绪  ·  {time.monotonic() - start:.1f} 秒")
    if not (staged / "index.html").is_file():
        raise StartupError("未找到新构建的网页，请检查 .local/launcher/build.log。")


def publish(staged, expected):
    """只有准备成功且原服务退出后才切换页面。启动失败时还原原网页。"""
    previous = staged.parent / "previous"
    if WEB.exists():
        WEB.rename(previous)
    try:
        staged.rename(WEB)
        return start_service(expected)
    except BaseException:
        if not staged.exists() and WEB.exists():
            WEB.rename(staged)
        if previous.exists():
            previous.rename(WEB)
        raise


def close_child(child):
    if child.poll() is None:
        child.send_signal(signal.SIGINT)
        try:
            child.wait(timeout=35)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGTERM)
            child.wait(timeout=10)


def start_service(expected):
    if listening(PORT):
        raise StartupError(f"{PORT} 端口已被占用，请检查后重试。")
    show("wait", "正在等待 API、原件存储与 Worker 心跳…")
    with (RUNTIME / "service.log").open("w") as log:
        child = subprocess.Popen(
            [sys.executable, "-m", "backend.manage", "serve"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        if (
            not wait_until(
                lambda: child.poll() is not None or (ready(expected) and worker_alive(child.pid)),
                60,
            )
            or child.poll() is not None
            or owner_pid() != child.pid
        ):
            raise StartupError("服务未就绪。请查看 .local/launcher/service.log")
    except BaseException:
        close_child(child)
        raise
    return child


def launch(args, expected):
    with exclusive():
        # 显式管理命令依靠系统进程身份，可处理 API 已无响应的情况。
        manage = args.stop or args.restart
        current = None if manage else running_version()
        pid = owner_pid() if current or (manage and listening(PORT)) else None
        if args.stop:
            if pid:
                stop(pid)
            else:
                show("ok", "当前没有 myRAG 服务在运行。")
            return None
        if current and not args.restart:
            if current != expected:
                show("warn", f"正在运行 v{current}，本项目已更新到 v{expected}。")
                if not sys.stdin.isatty():
                    raise StartupError("可用 --restart 切换到新版本。")
                choice = input("    输入 R 切换版本，或按回车继续使用已运行的版本  ").strip()
                args.restart = choice.lower() == "r"
            if not args.restart:
                if not ready(current) or not worker_alive(pid):
                    raise StartupError("现有 myRAG 未就绪，请检查 Docker 或用 --restart 重启。")
                show("ok", f"复用已运行的 myRAG v{current}，无需重复启动。")
                return None
        environment(False)
        section(3, "本地资料库")
        with tempfile.TemporaryDirectory(dir=RUNTIME, prefix="web-") as tmp:
            staged = Path(tmp) / "next"
            prepare(staged)
            if pid:
                stop(pid)
            return publish(staged, expected)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="./启动myRAG.command", description="myRAG 本地桌面启动器")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="只读检查，不启动、重启或推理")
    action.add_argument("--stop", action="store_true", help="仅停止本项目的 API 与 Worker")
    action.add_argument("--restart", action="store_true", help="准备成功后切换至本目录的版本")
    parser.add_argument("--detach", action="store_true", help="就绪后转入后台运行")
    parser.add_argument("--no-open", action="store_true", help="不打开浏览器")
    args = parser.parse_args(argv)
    started = time.monotonic()
    expected = version()
    action_name = "环境检查" if args.check else "停止服务" if args.stop else "本地资料库"
    rule = color("━" * min(56, max(18, shutil.get_terminal_size().columns - 5)), "2;36")
    print(
        "\n  "
        + color("◆  myRAG", "1;36")
        + "   "
        + color(f"v{expected}", "1;35")
        + "    "
        + action_name
    )
    print("  " + rule)
    if args.check:
        environment(True)
        section(3, "本地资料库")
        current = running_version()
        if current:
            pid = owner_pid()
            if not ready(current) or not worker_alive(pid):
                raise StartupError("API、数据库、原件存储、Worker 或网页尚未就绪。")
            show("ok", f"网页、数据库、存储与 Worker 正常  ·  v{current}")
            if current != expected:
                show("warn", f"服务版本较早，双击后输入 R 可切换到 v{expected}。")
        else:
            show("ok", f"{PORT} 端口空闲，可以启动。")
        print("\n  " + rule)
        show("ok", "检查完成。未启动服务或请求模型推理。")
        return 0

    child = launch(args, expected)
    if args.stop:
        return 0
    try:
        print("\n  " + rule)
        show("ok", color("资料库已就绪", "1;32") + f"  ·  {time.monotonic() - started:.1f} 秒")
        print("\n       " + color(ADDRESS, "1;4;36") + "\n", flush=True)
        if not args.no_open and capture("/usr/bin/open", ADDRESS) is None:
            show("warn", "无法自动打开浏览器，请访问上方地址。")
        if child is None:
            show("note", "原服务继续运行，可以关闭这个窗口。")
        elif args.detach:
            show("note", "已转入后台，可用 ./启动myRAG.command --stop 停止。")
        else:
            show("note", "保持此窗口打开  ·  按 Control+C 停止 API 与 Worker")
            if child.wait() not in (0, -signal.SIGINT, -signal.SIGTERM):
                raise StartupError("服务意外退出。请查看 .local/launcher/service.log")
    except KeyboardInterrupt:
        if child:
            print()
            close_child(child)
            show("ok", "本次启动的服务已停止。")
    return 0


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, interrupt)
    try:
        sys.exit(main())
    except StartupError as exc:
        show("error", str(exc))
    except KeyboardInterrupt:
        show("note", "本次操作已取消。")
        sys.exit(130)
    except subprocess.TimeoutExpired:
        show("error", "准备超时，请检查 Docker 状态和 .local/launcher/build.log。")
    except (ImportError, OSError, ValueError) as exc:
        show("error", f"启动异常（{type(exc).__name__}）。请检查依赖和项目配置。")
    sys.exit(1)
