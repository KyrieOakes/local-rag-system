"""office-v1 采集端只打开冻结清单、白名单原件和公开题面。"""

import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OFFICE = ROOT / "evaluation/office_v1"
# 独立钉住发布副本的清单。与原冻结包的差异由 test_office_distribution 单独核对。
DIGEST = "29b964dbbf6db7f1aa17fba55e117d379c8b8b050523f33687ac5b833401e6c1"
CLOCK = "2026-12-16T12:00:00+08:00"
SCALES = (100, 250, 500, 1000)
# 运行、采集、离线报告和历史复算共用。历史 M3～M5 保持原来单路口径。
HYBRID_STAGES = ("M5.5", "M5.6", "M6", "M6.1", "M7", "M7.5", "M7.6", "M8")
STAGES = ("M3", "M4", "M5", *HYBRID_STAGES)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checked(root, name, digest):
    relative = Path(name)
    if not relative.parts or relative.is_absolute() or ".." in relative.parts:
        raise ValueError("冻结文件路径越界")
    path = root
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("冻结文件清单不能包含软链接")
    if not path.is_file() or sha(path) != digest:
        raise ValueError("冻结文件缺失或摘要不一致")
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def verify(*, rebuild=False):
    hashes = read(checked(OFFICE, "sha256.json", DIGEST))
    for name in hashes:
        if name.endswith(".py"):
            checked(OFFICE, name, hashes[name])
    command = [sys.executable, "-B", "-m", "evaluation.office_v1.check"]
    if rebuild:
        command.append("--rebuild")
    result = json.loads(subprocess.check_output(command, cwd=ROOT))
    if result["sha256_file"] != DIGEST or (rebuild and not result["frozen_verified"]):
        raise ValueError("冻结版本校验未通过")
    return result


@dataclass(frozen=True)
class Snapshot:
    split: str
    scale: int | None
    documents: list
    questions: list

    @property
    def key(self):
        return f"scale-{self.scale}" if self.scale else self.split

    def track(self, name):
        if name == "retrieval":
            return [q for q in self.questions if "retrieval" in q["eval_tracks"]]
        if name == "answer" and self.scale is None:
            return self.questions
        raise ValueError("不支持的办公评测轨道")


def load_snapshot(split, scale=None):
    if split not in ("dev", "fixed") or (
        scale is not None and (split != "dev" or type(scale) is not int or scale not in SCALES)
    ):
        raise ValueError("只开放 dev、fixed 与规定的 dev 压力档")
    checksums = read(checked(OFFICE, "sha256.json", DIGEST))

    def table(name):
        return checked(OFFICE, name, checksums[name])

    def rows(name):
        return [json.loads(line) for line in table(name).read_text(encoding="utf-8").splitlines()]

    manifest = read(table("manifest.json"))
    if manifest["processing_mode"] != "local" or manifest["now"] != CLOCK:
        raise ValueError("处理模式或时钟变化")
    spec = manifest["splits"][split]
    questions = rows(spec["questions"])
    documents = spec["documents"]
    if scale:
        pressure = read(table(manifest["scale"]))
        documents = next(d["path"] for d in pressure["snapshots"] if d["count"] == scale)
        selected = {item["id"] for item in rows("scale/selection.jsonl")}
        questions = [q for q in questions if q["id"] in selected]
    docs = rows(documents)
    if len(questions) != (100 if scale else spec["question_count"]) or len(docs) != (
        scale or spec["physical_count"]
    ):
        raise ValueError("快照数量不一致")
    for doc in docs:
        part = doc["split"]
        if (
            part not in ({split, "scale"} if scale else {split})
            or not doc["path"].startswith(f"{part}/corpus/")
            or checksums[doc["path"]] != doc["sha256"]
            or doc["processing_mode"] != "local"
            or (doc["uploaded_by"], doc["space_id"]) not in (("u1", "team_a"), ("u2", "team_x"))
            or (scale and not doc["active"])
        ):
            raise ValueError("原件清单边界无效")
        table(doc["path"])
    if any(q["now"] != CLOCK or q["split"] != split for q in questions):
        raise ValueError("问题时钟或分组不匹配")
    return Snapshot(split, scale, docs, questions)
