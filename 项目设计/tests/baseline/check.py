"""Offline integrity check and cumulative comparison of observed test results."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_baseline():
    files = [ROOT / "manifest.json", *sorted((ROOT / "fixtures").glob("*.md"))]
    sums = json.loads((ROOT / "sha256.json").read_text(encoding="utf-8"))
    actual = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in files}
    require(sums == actual, "用例或资料与冻结版本不一致，请核对变更")
    data = json.loads(files[0].read_text(encoding="utf-8"))
    docs, cases = data["documents"], data["cases"]
    require({c["id"] for c in cases} == {f"BASE-{i:02d}" for i in range(1, 25)}
            and len(cases) == 24, "基线用例缺失或重复")
    require({d["path"] for d in docs.values()} == set(sums) - {"manifest.json"},
            "文件清单与资料不一致")
    for key, d in docs.items():
        lines = (ROOT / d["path"]).read_text(encoding="utf-8").splitlines()
        require(lines[:2] == ["# " + d["title"], d["business_date"] + " · " + d["kind"]]
                and len(lines) == 3 and lines[2].strip(), f"{key} 的资料与元数据不符")
    for case in cases:
        subset = set(case.get("dataset", data["default_dataset"]))
        require(subset <= set(docs) and case["expect"] and 1 <= case["phase"] <= 5,
                case["id"] + " 的样本或断言有误")
        for field, value in case["expect"].items():
            if field.endswith("_ids") and field != "model_ids":
                require(set(value) <= (subset | {"A", "B"} if case["id"] == "BASE-02" else subset),
                        case["id"] + " 的预期资料超出场景")
                require(all(docs[i]["space_id"] in data["access"][data["identity"]]
                            for i in value), case["id"] + " 引用了越权资料")
    return data


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def equal(field, expected, observed):
    if isinstance(expected, list) and isinstance(observed, list) and field != "model_ids":
        return sorted(map(encoded, expected)) == sorted(map(encoded, observed))
    return encoded(expected) == encoded(observed)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, help="由被测应用适配器导出的实测 JSON")
    parser.add_argument("--phase", type=int, choices=range(1, 6), default=5)
    args = parser.parse_args()
    data = load_baseline()
    print(f"基线完整性通过，共 {len(data['documents'])} 份资料，{len(data['cases'])} 个场景。")
    if not args.results:
        print("仅检查了基线文件。未执行应用，未验证业务功能。")
        return 0
    result = json.loads(args.results.read_text(encoding="utf-8"))
    require(result.get("version") == data["version"], "结果版本与基线不符")
    observations = result["observations"]
    require(isinstance(observations, dict), "observations 必须为对象")
    checks = [c for c in data["cases"] if c["phase"] <= args.phase]
    failures = 0
    for case in checks:
        name = case["id"]
        row = observations.get(name)
        issues = []
        if not isinstance(row, dict):
            issues.append("缺少实测记录")
        else:
            for field, expected in case["expect"].items():
                if field not in row or not equal(field, expected, row[field]):
                    issues.append(field)
            if case.get("audit") and (row.get("audit_passed") is not True
                                      or not str(row.get("audit_note") or "").strip()):
                issues.append("缺少已通过的语义核对及说明")
        if issues:
            failures += 1
            print(name, "未通过", "、".join(issues))
    print(f"阶段 1–{args.phase} 累计通过 {len(checks) - failures}/{len(checks)}，"
          f"尚未纳入本阶段 {len(data['cases']) - len(checks)} 项。")
    return int(failures > 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
        print("校验输入有误", exc, file=sys.stderr)
        sys.exit(2)
