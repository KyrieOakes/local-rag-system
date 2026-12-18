"""只读取当前仓库配置。数据库地址、角色和库名不继承旧项目的 DATABASE_URL。"""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
MAX_ITEM = 10 * 1024 * 1024
MAX_BATCH = 200 * 1024 * 1024
MAX_FILES = 100


def _env() -> dict[str, str]:
    values = dotenv_values(ROOT / ".env", interpolate=False)
    return {k: v for k, v in {**values, **os.environ}.items() if k.startswith("MYRAG_") and v}


@dataclass(frozen=True)
class Settings:
    files: Path
    db_port: int
    db_password: str = field(repr=False)
    schema: str = "app"
    run_id: str = "M7.6"
    text_target: int = 600
    text_overlap_pct: int = 0

    @property
    def text_profile(self):
        return f"structure-{self.text_target}-{self.text_overlap_pct}-v1"

    def __post_init__(self):
        if (
            type(self.text_target) is not int
            or self.text_target not in (300, 600)
            or type(self.text_overlap_pct) is not int
            or self.text_overlap_pct not in (0, 10)
            or (self.schema == "app" and (self.text_target, self.text_overlap_pct) != (600, 0))
        ):
            raise ValueError("切块实验参数只允许在独立测试库使用")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.run_id) or self.run_id.lower().startswith(
            "sk-"
        ):
            raise ValueError("MYRAG_RUN_ID 仅允许非敏感的英文、数字、点、下划线和连字符。")
        if self.schema != "app" and not re.fullmatch(r"test_[a-f0-9]{32}", self.schema):
            raise ValueError("测试必须使用本次独立生成的 schema")
        if not self.db_password:
            raise ValueError("本机数据库未配置，请从根目录运行 python -m backend.manage init")

    @property
    def database(self) -> str:
        return "myrag_dev" if self.schema == "app" else "myrag_test"

    @classmethod
    def load(cls):
        env = _env()
        files = ROOT / env.get("MYRAG_FILE_STORAGE_ROOT", "data/files")
        return cls(
            files.resolve(),
            int(env.get("MYRAG_DB_PORT", 15433)),
            env.get("MYRAG_DEV_PASSWORD", ""),
            run_id=env.get("MYRAG_RUN_ID", "M7.6"),
        )

    @classmethod
    def for_test(cls, files: Path, schema: str):
        if schema == "app":
            raise ValueError("不可使用开发 schema 测试")
        env = _env()
        return cls(
            files.resolve(),
            int(env.get("MYRAG_DB_PORT", 15433)),
            env.get("MYRAG_TEST_PASSWORD", ""),
            schema,
            run_id="M7-evaluation",
        )
