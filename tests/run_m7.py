"""M7 正式阶段 5 累计验收，保留独立附加场景、解析专项与配对演示。"""

from tests import run_m5

PHASE = 5


def collect(out):
    return run_m5.collect(out, phase=PHASE)


if __name__ == "__main__":
    raise SystemExit(run_m5.main(phase=PHASE))
