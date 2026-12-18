"""统一的原文定位契约。页、段、表、行和图从 1 开始，框相对原画布左上角。"""

from dataclasses import dataclass, field


class IngestionError(ValueError):
    """可直接向用户展示的安全错误。不得包含原文、路径或第三方库的诊断信息。"""


@dataclass
class Part:
    text: str
    kind: str
    locator: dict
    source: str = "native"
    confidence: float | None = None
    level: int = 0
    cells: list[str] = field(default_factory=list)


@dataclass
class Parsed:
    parts: list[Part] = field(default_factory=list)
    pages: list[dict] = field(default_factory=list)
    review: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)


@dataclass
class OCRLine:
    text: str
    bbox: list[float]
    confidence: float


@dataclass
class Recognition:
    lines: list[OCRLine] = field(default_factory=list)
    review: list[str] = field(default_factory=list)
    angle: float = 0.0
    elapsed_ms: float = 0.0
