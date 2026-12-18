"""office-v1 的独立规模对照。只读开发集及手写短笺，不读其他划分。"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
import json
import re
import unicodedata

from backend.app.text_index import make_chunks, parse_text

from .core import HOME, code, in_scope, line_at, read_rows, safe, sha, write_json, write_rows

SOURCE = Path(__file__).resolve().parent / "source"
UNITS = ("d01", "d02", "d03", "d04", "d05")
SIZES = (100, 250, 500, 1000)
PER_PROJECT = 20
VERSION = "office-v1-scale"


@dataclass(frozen=True)
class Target:
    key: str
    terms: tuple[str, ...]
    note: str
    hooks: tuple[str, ...] = ()


def _norm(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in text if c.isalnum())


def _distinct(texts):
    """去编号字符三元组的全量交并比检测。倒排表只跳过交集为空的对。"""
    posting = defaultdict(list)
    sentences = set()
    lengths = []
    largest = 0.0
    for pos, text in enumerate(texts):
        cleaned = "".join(c for c in _norm(text) if not c.isnumeric())
        if len(cleaned) < 35:
            raise ValueError(f"短笺正文过短，序号 {pos + 1}")
        for segment in re.split(r"[。！？]", text):
            sentence = "".join(c for c in _norm(segment) if not c.isnumeric())
            if len(sentence) >= 14:
                if sentence in sentences:
                    raise ValueError(f"短笺出现重复长句，序号 {pos+1}")
                sentences.add(sentence)
        grams = {cleaned[i:i + 3] for i in range(len(cleaned) - 2)}
        matches = Counter()
        for gram in grams:
            matches.update(posting[gram])
            posting[gram].append(pos)
        for other, common in matches.items():
            ratio = common / (len(grams) + lengths[other] - common)
            largest = max(largest, ratio)
            if ratio >= 0.50:
                raise ValueError(f"短笺近重复，序号 {other + 1}、{pos + 1}")
        lengths.append(len(grams))
    return round(largest, 5)


def _verify_chain(frames):
    previous = []
    for size, docs in frames.items():
        if len(docs) != size or size <= len(previous) or docs[:len(previous)] != previous:
            raise ValueError("压力档位数量或前缀异常")
        if any(len({d[key] for d in docs}) != size for key in ("doc_id", "version_id")):
            raise ValueError("压力库存在重复逻辑文件或版本")
        for d in docs:
            if (d["active"] is not True or d["space_id"] != "team_a"
                    or d["uploaded_by"] != "u1" or d["processing_mode"] != "local"
                    or d["split"] not in ("dev", "scale")):
                raise ValueError("压力库混入非发布版、未授权资料或其他划分")
        previous = docs


def _read_corpus(root, row):
    if row["split"] not in ("dev", "scale") or not row["path"].endswith((".md", ".txt")):
        raise ValueError("压力库路径越界")
    current = safe(root, row["path"], row["split"] + "/corpus/")
    if sha(current) != row["sha256"]:
        raise ValueError(f"压力库原件缺失或摘要错误 {row['doc_id']}")
    return current.read_bytes().decode("utf-8-sig")


def _audit_target(target, q, gold, base, texts, additions):
    """检查每个 AND 组的所有 OR 位置。additions 是可见新增文档的标准化文本。"""
    if (target.key != q["id"] or q["id"] != gold["id"] or q["split"] != "dev"
            or q["user_id"] != "u1" or q["space_id"] != "team_a" or "retrieval" not in q["eval_tracks"]
            or gold["expected_action"] not in ("answer", "clarify") or not gold["evidence_groups"]):
        raise ValueError(f"不适用的压力问题 {target.key}")
    quotes = []
    evidence_docs = set()
    for group in gold["evidence_groups"]:
        if not group["alternatives"]:
            raise ValueError(f"缺少证据 {target.key}")
        for a in group["alternatives"]:
            doc = base.get(a["doc_id"])
            if (not doc or doc["split"] != "dev" or not in_scope(doc, q)
                    or doc["version_id"] != a["version_id"]):
                raise ValueError(f"压力基座未覆盖已授权版本 {target.key}")
            body = texts[doc["doc_id"]]
            lo, hi = a["start_char"], a["end_char"]
            if not 0 <= lo < hi <= len(body) or body[lo:hi] != a["quote"]:
                raise ValueError(f"压力基座证据定位错误 {target.key}")
            for idx, key in ((lo, "start_line"), (hi - 1, "end_line")):
                if a[key] != line_at(body, idx):
                    raise ValueError(f"压力基座行号错误 {target.key}")
            quotes.append(_norm(a["quote"]))
            evidence_docs.add(doc["doc_id"])
    if evidence_docs != set(gold["expected_doc_ids"]):
        raise ValueError(f"压力题目资料集合与证据不一致 {target.key}")
    cues = {_norm(s) for s in target.terms}
    if (not cues or min(map(len, cues)) < 2 or len(_norm(target.note)) < 8
            or not any(cue in src for cue in cues for src in [_norm(q["question"]), *quotes])):
        raise ValueError(f"未绑定题意的保留线索 {target.key}")
    phrases = cues | set(quotes)
    for note in additions:
        if any(term in note for term in phrases):
            raise ValueError(f"新增材料命中保留对象或标准原句 {target.key}，须逐项复核")
    return len(quotes)


def _source_rows(path, width):
    raw = safe(SOURCE, path.relative_to(SOURCE).as_posix()).read_bytes()
    if not raw.endswith(b"\n") or b"\r" in raw:
        raise ValueError("压力底稿必须为 LF 结尾")
    for n, line in enumerate(raw.decode("utf-8").splitlines(), 1):
        fields = line.split("|")
        if len(fields) != width or not all(x and x.strip() == x for x in fields):
            raise ValueError(f"压力底稿字段错误 {path.name}:{n}")
        yield fields


def _notes(unit, ordinal):
    """短笺标题、正文逐条编写。日期、作者与编号按底稿顺序确定。"""
    plan = safe(SOURCE, unit + "/plan.txt").read_text(encoding="utf-8").splitlines()
    project = plan[0].split("|")[0]
    authors = [line.split("|") for line in plan[1:] if not line.startswith("e")]
    drafts = list(_source_rows(SOURCE / "pressure" / (unit + ".txt"), 2))
    if len(drafts) != (SIZES[-1] - SIZES[0]) // len(UNITS):
        raise ValueError(f"{unit} 短笺配额错误")
    dates = [date(2026, 1, 5) + timedelta(days=i) for i in range(345)]
    dates = [d for d in dates if d.weekday() < 5]
    for index, (title, body) in enumerate(drafts):
        if not re.fullmatch(r"[\w·、（）—]{3,32}", title):
            raise ValueError(f"{unit} 第 {index+1} 项的标题不合规")
        # 逐档分散到全年工作日。同序号的不同项目交错排期。
        day = dates[(index * 79 + ordinal * 11) % len(dates)].isoformat()
        code, author, _ = authors[(index + ordinal) % len(authors)]
        kind = "开发日志"
        ext = ".md" if index % 3 else ".txt"
        heading = "# " if ext == ".md" else ""
        content = f"{heading}{title}\n{day} · {kind}\n项目：{project}\n作者：{author}\n\n{body}\n".encode()
        key = f"scale-{unit}-{index + 1:03d}"
        relative = f"{project}/现场札记/{title}{ext}"
        row = {
            "doc_id": key, "version_id": key + "-r1", "active": True, "split": "scale",
            "path": "scale/corpus/" + relative, "relative_path": relative, "project": project,
            "sha256": sha256(content).hexdigest(), "event_ids": [key + "-event"],
            "family_id": key + "-family", "title": title, "kind": kind, "author_id": unit + code,
            "uploaded_by": "u1", "uploaded_at": day + "T20:30:00+08:00",
            "business_date": day, "space_id": "team_a", "batch_id": "scale-" + day,
            "processing_mode": "local", "char_count": len(content.decode()), "date_spans": [day],
            "meeting_id": None, "exceptions": [],
        }
        yield row, content, body


def _base(rows, targets, gold, projects):
    """尽收选中题所有替代来源，各项目剩余名额只按稳定摘要补齐。"""
    required = {a["doc_id"] for t in targets for g in gold[t.key]["evidence_groups"] for a in g["alternatives"]}
    result = []
    for project in projects:
        pool = [d for d in rows if d["project"] == project and d["active"] and d["space_id"] == "team_a"]
        if len(pool) < PER_PROJECT:
            raise ValueError(f"{project} 没有足够的授权开发资料")
        pool.sort(key=lambda d: (d["doc_id"] not in required, d["sha256"], d["doc_id"]))
        result.extend(pool[:PER_PROJECT])
    if required - {d["doc_id"] for d in result}:
        raise ValueError("选择的压力问题所需资料不适合最小档")
    return result


def _overlap(target, question, gold, increments, project):
    """每批都要有可见的同词异事干扰项。只核对开发集中的问题与原句，不向检索器传词。"""
    sources = [_norm(question["question"])] + [_norm(a["quote"])
               for group in gold["evidence_groups"] for a in group["alternatives"]]
    hooks = {_norm(word) for word in target.hooks}
    if not hooks or any(len(h) < 2 or h == _norm(project)
                        or not any(h in s for s in sources) for h in hooks):
        raise ValueError(f"未绑定原题或证据的干扰词 {target.key}")
    counts = [sum(any(h in text for h in hooks) for text in values) for values in increments]
    if not all(counts):
        raise ValueError(f"压力增量缺少可见的相近事项 {target.key}，各批命中 {counts}")
    return counts


def _check_note_links(notes, hooks):
    """每份新增原件本身应含本项目至少一题的干扰词，忽略自动附带的元数据。"""
    count = 0
    for project, snippet in notes:
        if not any(word in snippet for word in hooks[project]):
            raise ValueError(f"压力增量无本项目干扰词，序号 {count + 1}")
        count += 1
    return count


def _profiles(root, base, extras, sizes):
    """只在内存使用 M2 公开解析和结构切块函数，按档报告真实文档负载。"""
    files = [(d, safe(root, d["path"], "dev/corpus/").read_bytes()) for d in base]
    files.extend((d, raw) for d, raw, _ in extras)
    counts = Counter()
    char_counts, chunk_counts, stats = [], [], {}
    for i, (doc, data) in enumerate(files, 1):
        chunks = make_chunks(parse_text(doc["relative_path"], data), target=600, strategy="structure", overlap=0)
        if not chunks:
            raise ValueError("压力库资料无正文")
        counts.update(bytes=len(data), chars=doc["char_count"], chunks=len(chunks),
                      estimated_tokens=sum(c.token_count for c in chunks))
        char_counts.append(doc["char_count"])
        chunk_counts.append(len(chunks))
        if i in sizes:
            stats[str(i)] = dict(counts)
            for key, values in (("chars", char_counts), ("chunks", chunk_counts)):
                ordered = sorted(values)
                stats[str(i)][key + "_min_p50_p95_max"] = [
                    ordered[0], ordered[(i - 1)//2], ordered[(95*i - 1)//100], ordered[-1],
                ]
    return stats


def _targets(unit):
    source = SOURCE / "pressure" / (unit + "-targets.txt")
    for n, terms, hooks, note in _source_rows(source, 4):
        if not re.fullmatch(r"\d{1,2}", n) or not 1 <= int(n) <= 40:
            raise ValueError(f"{unit} 项目内题目行号不合法")
        yield Target(code("Q", unit, int(n)), tuple(terms.split(",")), note, tuple(hooks.split(",")))


def _derive(root, units=None):
    units = units or UNITS
    sizes = tuple(s * len(units) // len(UNITS) for s in SIZES)
    dev = root / "dev"
    if dev.is_symlink() or any((dev / f"{x}.jsonl").is_symlink() for x in ("documents", "questions", "gold")):
        raise ValueError("压力库输入不得使用软链接")
    documents = read_rows(dev / "documents.jsonl")
    questions = {q["id"]: q for q in read_rows(dev / "questions.jsonl")}
    gold = {g["id"]: g for g in read_rows(dev / "gold.jsonl")}
    targets = [target for unit in units for target in _targets(unit)]
    if (len(targets) != sizes[0] or len({t.key for t in targets}) != len(targets)
            or any(t.key not in questions or t.key not in gold for t in targets)):
        raise ValueError(f"压力问题必须是 {sizes[0]} 个不同的开发题")
    extras = [entry for batch in zip(*(_notes(u, UNITS.index(u)) for u in units), strict=True)
              for entry in batch]
    rows = [d for d, _, _ in extras]
    if len({r["title"] for r in rows}) != len(rows):
        raise ValueError("新增短笺标题重复")
    max_sim = _distinct(body for _, _, body in extras)
    projects = sorted({r["project"] for r in rows})
    base = _base(documents, targets, gold, projects)
    all_rows = base + rows
    frames = {size: all_rows[:size] for size in sizes}
    _verify_chain(frames)
    by_id = {d["doc_id"]: d for d in base}
    texts = {k: _read_corpus(root, d) for k, d in by_id.items()}
    norms = [_norm(content.decode()) for _, content, _ in extras]
    snippets = [_norm(d["title"] + body) for d, _, body in extras]
    project_counts, task_counts, pair_counts = Counter(), Counter(), Counter()
    overlaps = Counter()
    local_hooks = defaultdict(set)
    scope_sizes = defaultdict(list)
    positions = groups = 0
    for target in targets:
        q, g = questions[target.key], gold[target.key]
        extra_q = dict(q, split="scale")
        matching = [in_scope(d, extra_q) for d in rows]
        visible = [text for text, fits in zip(norms, matching, strict=True) if fits]
        count = sum(in_scope(d, q) for d in base)
        for size in sizes:
            in_range = count + sum(matching[:size - len(base)])
            scope_sizes[str(size)].append(in_range)
            pair_counts[str(size)] += in_range
        positions += _audit_target(target, q, g, by_id, texts, visible)
        groups += len(g["evidence_groups"])
        project = by_id[g["evidence_groups"][0]["alternatives"][0]["doc_id"]]["project"]
        increments = [[snippets[i] for i in range(lo - len(base), hi - len(base)) if matching[i]]
                      for lo, hi in zip(sizes, sizes[1:])]
        hits = _overlap(target, q, g, increments, project)
        local_hooks[project].update(_norm(hook) for hook in target.hooks)
        for size, n in zip(sizes[1:], hits, strict=True):
            overlaps[str(size)] += n
        project_counts[project] += 1
        task_counts[q["task"]] += 1
    if project_counts != Counter({k: PER_PROJECT for k in projects}):
        raise ValueError("压力题目未按项目均衡抽取")
    matched = _check_note_links(((d["project"], s) for d, s in zip(rows, snippets, strict=True)), local_hooks)
    summary = {
        "new_documents_with_topic_overlap": matched,
        "version": VERSION, "source_split": "dev", "user_id": "u1", "space_id": "team_a",
        "processing_mode": "local", "questions": len(targets), "projects": dict(project_counts),
        "tasks": dict(task_counts), "evidence_groups": groups, "positions": positions,
        "scoped_question_document_pairs": dict(pair_counts), "extra_documents": len(rows),
        "max_extra_trigram_jaccard": max_sim,
        "scope_min_max": {k: [min(values), max(values)] for k, values in scope_sizes.items()},
        "new_topic_overlap_pairs": dict(overlaps),
        "loads": _profiles(root, base, extras, sizes),
    }
    return frames, [{"id": t.key} for t in targets], extras, summary


def _manifest(root, summary):
    def reference(name):
        return {"path": name, "sha256": sha(root / name)}
    return {
        **summary, "selection": reference("scale/selection.jsonl"),
        "snapshots": [dict(reference(f"scale/{size}/documents.jsonl"), count=size) for size in SIZES],
    }


def build(root: Path) -> None:
    directory = root / "scale"
    if directory.is_symlink() or directory.exists():
        raise ValueError("拒绝覆盖压力库")
    frames, selected, extras, summary = _derive(root)
    directory.mkdir()
    for doc, data, _ in extras:
        path = root / doc["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(data)
    for size, docs in frames.items():
        write_rows(directory / str(size) / "documents.jsonl", docs)
    write_rows(directory / "selection.jsonl", selected)
    write_json(directory / "manifest.json", _manifest(root, summary))


def validate(root: Path) -> dict:
    directory = root / "scale"
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("独立压力库目录无效")
    frames, selected, extras, summary = _derive(root)
    expected = {"scale/selection.jsonl", "scale/manifest.json"}
    expected.update(f"scale/{s}/documents.jsonl" for s in SIZES)
    expected.update(doc["path"] for doc, _, _ in extras)
    actual = set()
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError("压力目录禁止软链接")
        if path.is_file() and path.name != ".DS_Store":
            actual.add(path.relative_to(root).as_posix())
    if actual != expected:
        raise ValueError("压力库缺失文件或混入白名单外资料")
    snapshots = {s: read_rows(directory / str(s) / "documents.jsonl") for s in SIZES}
    _verify_chain(snapshots)
    if snapshots != frames or read_rows(directory / "selection.jsonl") != selected:
        raise ValueError("压力清单与已审核的开发材料或问题选择不一致")
    for doc, data, _ in extras:
        if _read_corpus(root, doc).encode() != data:
            raise ValueError("压力原件与底稿不符")
    if json.loads((directory / "manifest.json").read_bytes()) != _manifest(root, summary):
        raise ValueError("压力库快照摘要或统计不符")
    return {**summary, "sizes": list(SIZES)}


def _test_unit():
    """采编时只查某个开发项目。本入口不产生冻结结果。"""
    import argparse
    import tempfile
    from .build import make_split

    parser = argparse.ArgumentParser(description="校验单个开发项目的压力增量")
    parser.add_argument("--unit", required=True, choices=UNITS)
    unit = parser.parse_args().unit
    with tempfile.TemporaryDirectory(dir=HOME) as name:
        root = Path(name)
        make_split(root, "dev", (unit,))
        try:
            summary = _derive(root, (unit,))[-1]
        except ValueError as err:
            message = str(err)
            for i in range(1, 41):
                message = message.replace(code("Q", unit, i), f"第{i}题")
            parser.error(message)
        print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _test_unit()
