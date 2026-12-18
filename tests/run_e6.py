"""M6 单因素本机实测。先在隔离进程采集，完成后由 evaluation.e6_report 计分。"""

import argparse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tests.office_source import CLOCK, DIGEST, ROOT, save, sha, verify
from tests.run_office import collect


def run(suite, output):
    if suite not in ("chunks", "rerank"):
        raise ValueError("未知实验")
    validation = verify()
    output.mkdir(exist_ok=False, parents=True)
    save(output / "validation.json", validation)
    files = [
        *sorted((ROOT / "tests").glob("office_*.py")),
        ROOT / "tests/m6_collect.py",
        ROOT / "tests/run_office.py",
        Path(__file__),
        ROOT / "evaluation/M6检索实验设计.md",
    ]
    adapters = {p.name: sha(p) for p in files}
    config = {
        "version": "office-v1",
        "stage": "M6",
        "split": "dev",
        "suite": suite,
        "clock": CLOCK,
        "dataset_sha256": DIGEST,
        "mode": "local",
        "adapters": adapters,
        "created_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    }
    save(output / "environment.json", config)
    collect(output, "M6", suite)
    if any(sha(p) != adapters[p.name] for p in files):
        raise ValueError("实验中适配器或设计发生变化")
    from evaluation.e6_report import report

    report(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["chunks", "rerank"], required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.suite, args.output.resolve())
