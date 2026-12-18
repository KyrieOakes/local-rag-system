"""显式安装 BAAI 发布的固定版本，服务运行时只读本地，不下载或执行远程代码。"""

import hashlib
import subprocess
import sys
from pathlib import Path

MODEL = "BAAI/bge-reranker-v2-m3"
VERSION = "e099d4b9cdbd291b1569d416f19aaa6523570bc3"
ROOT = Path(sys.prefix) / "var"
WEIGHTS = ROOT / "cache" / "myrag" / MODEL / VERSION
FILES = {
    "config.json": "13dcd6c31d9fec9d1d8e158702072f62d7fa7d312a64b9fe057bec9a08cfe41a",
    "tokenizer_config.json": "7e4c1cc848840aeccdd763458c18dd525eb0f795c992e00ebe9c28554e7db2d4",
    "special_tokens_map.json": "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835",
    "tokenizer.json": "69564b696052886ed0ac63fa393e928384e0f8caada38c1f4864a9bfbf379c15",
    "model.safetensors": "d9e3e081faff1eefb84019509b2f5558fd74c1a05a2c7db22f74174fcedb5286",
}


def valid(path):
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == FILES[path.name]


def install():
    if Path(sys.prefix).name != "localrag":
        raise SystemExit("请使用 Miniconda localrag 环境。")
    staging = ROOT / "tmp" / "myrag-rerank" / VERSION
    for folder in (WEIGHTS, staging):
        folder.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        dest = WEIGHTS / name
        if valid(dest):
            continue
        if dest.exists():
            raise SystemExit(f"缓存摘要不一致，请检查 {name}。")
        part = staging / name
        if not valid(part):
            subprocess.run(
                [
                    "curl",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "-fsSL",
                    "--retry",
                    "2",
                    "--connect-timeout",
                    "15",
                    "--max-time",
                    "600",
                    "--continue-at",
                    "-",
                    "--output",
                    str(part),
                    f"https://modelscope.cn/models/{MODEL}/resolve/master/{name}",
                ],
                check=True,
            )
        if not valid(part):
            raise SystemExit(f"校验不通过，拒绝安装 {name}。")
        part.replace(dest)
        print(f"{name} 摘要通过", flush=True)


if __name__ == "__main__":
    install()
