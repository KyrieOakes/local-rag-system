"""办公集独立回归。先用隔离进程采集，再离线计分，绝不修改冻结交付物。"""

import argparse
import os
import platform
import subprocess
import sys
import tarfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from dotenv import dotenv_values

from tests.office_judge import CLOUD_MODE, DEFAULT_LIMIT, CloudBudget, config_for, uses_cloud
from tests.office_parallel import concurrency
from tests.office_source import CLOCK, DIGEST, ROOT, STAGES, read, save, sha, verify

BACKUP = ROOT / ".local/backups/20261216-1644-before-m4/source.tar.gz"
ARCHIVE_SHA = "e5210af62a9662cac72187ea0824befa60c00de3f5c186d5e38119560604d943"
M3_HASHES = ROOT / "reports/M3/20261216-161601-基础检索/fingerprints.sha256"


@contextmanager
def source(stage):
    if stage != "M3":
        yield ROOT
        return
    if not BACKUP.is_file() or sha(BACKUP) != ARCHIVE_SHA:
        raise ValueError("缺少已核验的 M3 源码归档。禁止用当前代码冒充 M3")
    expected = {}
    for line in M3_HASHES.read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        if name.startswith("backend/"):
            expected[name] = digest
    with TemporaryDirectory(dir=ROOT / ".local", prefix="office-m3-") as folder:
        base = Path(folder)
        with tarfile.open(BACKUP) as archive:
            for name, digest in expected.items():
                member = archive.getmember(name)
                if not member.isfile() or ".." in Path(name).parts:
                    raise ValueError("M3 归档成员无效")
                dest = base / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(archive.extractfile(member).read())
                if sha(dest) != digest:
                    raise ValueError("M3 归档和当时的校验记录不一致")
        yield base


def collect(output, stage, suite):
    # 不将任何供应商凭据传入旧版本。新旧后端均只运行临时测试 schema。
    env = {
        k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR", "LANG", "LC_ALL") if k in os.environ
    }
    values = {**dotenv_values(ROOT / ".env", interpolate=False), **os.environ}
    for k in ("MYRAG_TEST_PASSWORD", "MYRAG_DB_PORT"):
        if values.get(k):
            env[k] = values[k]
    # 只继承当前编号的进程覆盖值。默认配置仍由后端自行读取，清单不含密钥或服务地址。
    if uses_cloud(stage, suite):
        model_id = (values.get("LLM_DEFAULT_ID") or "1").strip()
        for key in (
            "LLM_DEFAULT_ID",
            *(
                f"LLM_{model_id}_{field}"
                for field in ("MODEL", "BASE_URL", "DISPLAY_NAME", "API_KEY")
            ),
            "OFFICE_CNY_LIMIT",
        ):
            if key in os.environ:
                env[key] = os.environ[key]
    with source(stage) as folder:
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tests.office_collect",
                "--output",
                str(output),
                "--stage",
                stage,
                "--suite",
                suite,
                "--source",
                str(folder),
            ],
            env=env,
            cwd=ROOT,
            check=True,
        )


def run(output, stage, suite):
    output.mkdir(parents=True, exist_ok=False)
    start = datetime.now(ZoneInfo("Asia/Shanghai"))
    validation = verify()
    save(output / "validation.json", validation)
    adapters = {p.name: sha(p) for p in sorted((ROOT / "tests").glob("office_*.py"))}
    adapters["run_office.py"] = sha(Path(__file__))
    config = {
        "version": "office-v1",
        "created_at": start.isoformat(),
        "stage": stage,
        "run_id": output.name,
        "mode": "local",
        "suite": suite,
        "clock": CLOCK,
        "timezone": "Asia/Shanghai",
        "dataset_sha256": DIGEST,
        "adapters": adapters,
        "python": platform.python_version(),
        "platform": platform.system(),
        "architecture": platform.machine(),
        "retrieval": {"limit": 10, "allow_cloud": False, "allow_rerank": False},
        "answer": {"allow_cloud": False, "stream": False, "feedback": False},
        "archive_sha256": ARCHIVE_SHA if stage == "M3" else None,
    }
    if uses_cloud(stage, suite):
        from backend.app.chat import load_chat

        config["mode"] = CLOUD_MODE
        config["answer"].update(config_for(load_chat(), stage=stage))
        workers = concurrency(
            os.getenv(
                "OFFICE_CONCURRENCY", "8" if config["answer"]["provider"] == "deepseek" else "1"
            )
        )
        config["answer"]["concurrency"] = workers
        budget = CloudBudget(os.getenv("OFFICE_CNY_LIMIT", DEFAULT_LIMIT))
        config["stop_after_cny"] = str(budget.limit)
        print(
            f"{config['answer']['provider']} {config['answer']['model']} · 问答并发 {workers} · 本机向量 · 关闭精排 · 每题后检查已知标价估算 {budget.limit} 元观察线",
            flush=True,
        )
    save(output / "environment.json", config)
    collect(output, stage, suite)
    if any(sha(ROOT / "tests" / file) != digest for file, digest in adapters.items()):
        raise RuntimeError("采集过程中评测适配器发生变化")
    if suite == "candidates":
        top = output / "dev-retrieval.top30.json"
        rows = read(top)
        if len(rows) != 144 or not all(rows.values()):
            raise ValueError("开发组候选不完整")
        save(output / "capture.json", {"sha256": sha(top), "questions": len(rows)})
        print(f"开发组候选 {top}")
        return
    from tests.office_report import report

    failed = report(output, config, read(output / "source.json"))
    print(f"报告 {output / 'summary.md'}")
    if failed:
        raise SystemExit("存在执行失败或来源异常，详见本轮报告")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument(
        "--suite", choices=["dev", "main", "scale", "all", "candidates"], default="main"
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.output.resolve(), args.stage, args.suite)
