"""Convert an immutable VCSum release to a transcript-only development corpus."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZipFile

SPLITS = ("dev", "train", "test")
FILES = ("overall_context.txt", "overall_highlights.txt") + tuple(
    f"{kind}_{split}.txt" for kind in ("long", "short") for split in SPLITS
)
# Hand-checked offsets into joined original utterances, zero based, end exclusive.
CONTEXT_SHA = "12814cb3f20bde67ef785fad89b7720e21761e3f8d8d2d3efc7dedccb2dd76af"
QUESTIONS = [
    (60, 9, 158, 164, "美国文学那场分享，讲者开场提出的两个关键词是什么？"),
    (102, 8, 81, 99, "谈新基建时，嘉宾认为数字基建的信任基础是什么？"),
    (224, 5, 78, 93, "流浪地球的投资方提到，什么时候决定做这个项目？"),
    (224, 9, 135, 145, "谈到家庭观影时，发言人提到流浪地球选了哪个档期？"),
    (65, 17, 188, 199, "南科大讨论开源俱乐部时，想鼓励学长担任什么角色？"),
    (69, 1, 76, 87, "投资论坛开头，嘉宾给自己做的投资组合起了什么名字？"),
    (13, 0, 449, 459, "讨论比特币发明者的讽刺时，提到法币经济体系的什么弱点？"),
    (188, 4, 216, 229, "金融科技圆桌中，发言人用什么比喻形容数字产业化的数据隔离问题？"),
    (217, 0, 8, 31, "农业农村经济转型那场论坛的完整主题是什么？"),
    (153, 0, 120, 137, "汽车芯片供应链讨论中，主持人的第三个问题站在哪些供应商的角度？"),
]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_inputs(path):
    path = path.resolve()
    if path.is_dir():
        choices = [p for p in (path, path / 'vcsum_data', path / 'VCSum-main/vcsum_data',
                               path / 'VCSum-main.zip') if p.is_file() or (p / FILES[0]).is_file()]
        if not choices:
            raise ValueError(f"No VCSum input under {path}")
        copies = []
        for p in choices:
            if p.is_file():
                copies.append(read_inputs(p))
            else:
                if not all((p / f).resolve().is_relative_to(path) for f in FILES):
                    raise ValueError("Input escapes dataset directory")
                copies.append({f: (p / f).read_bytes() for f in FILES})
        if any(c != copies[0] for c in copies):
            raise ValueError("Conflicting VCSum inputs")
        return copies[0]

    # Read only known members in memory. Never extract user-supplied paths.
    data = {}
    with ZipFile(path) as archive:
        for member in archive.infolist():
            p = PurePosixPath(member.filename)
            if p.is_absolute() or '..' in p.parts or '\\' in member.filename:
                raise ValueError(f"Unsafe member {p}")
            if p.parent.name == 'vcsum_data' and p.name in FILES:
                if p.name in data or member.file_size > 64 * 1024**2:
                    raise ValueError(f"Duplicate or oversized {p}")
                data[p.name] = archive.read(member)
    if set(data) != set(FILES):
        raise ValueError("Incomplete VCSum zip")
    return data


def records(data, name):
    seen = set()
    for line, raw in enumerate(data[name].splitlines(), 1):
        try:
            row = json.loads(raw)
            key = row["id"]
            if not isinstance(key, str) or key in seen or not isinstance(row["av_num"], int):
                raise ValueError("duplicate or invalid id/av_num")
            seen.add(key)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{name}:{line}: {exc}") from exc
        yield key, row
    if not seen:
        raise ValueError(f"Empty input {name}")


def audit(data):
    meetings = dict(records(data, FILES[0]))
    highlights = dict(records(data, FILES[1]))
    groups, warnings, videos, segments = {}, [], set(), {}
    hashes = {}
    for key, m in meetings.items():
        turns = m.get('context')
        if (not key.isdecimal() or not turns or len(turns) != len(m['speaker'])
                or m['av_num'] in videos or not isinstance(turns, list)):
            raise ValueError(f"Invalid meeting {key}")
        videos.add(m['av_num'])
        for i, t in enumerate(turns):
            if not isinstance(t, list) or not all(isinstance(s, str) for s in t) or not ''.join(t).strip():
                raise ValueError(f"Bad utterance {key}/{i}")
        h = highlights.get(key, {})
        if h.get('av_num') != m['av_num'] or len(h.get('highlights', [])) != len(turns):
            warnings.append([key, 'highlights alignment'])
        bounds = m['eos_index']
        if bounds != sorted(set(bounds)) or not bounds or bounds[-1] != len(turns)-1 or bounds[0] < 0:
            warnings.append([key, 'invalid eos_index', bounds])
        # Fingerprint long sentences for cross-split near duplicate detection.
        hashes[key] = {digest(s.strip().encode()) for t in turns for s in t if len(s.strip()) >= 24}
    if highlights.keys() - meetings.keys():
        raise ValueError("Orphan highlights")
    for split in SPLITS:
        for key, row in records(data, f"long_{split}.txt"):
            if key in groups or key not in meetings or row['av_num'] != meetings[key]['av_num']:
                raise ValueError(f"Invalid split or video {split}/{key}")
            groups[key] = split
            if not row.get('summary') or row.get('eos_index') != meetings[key]['eos_index']:
                warnings.append([key, 'long annotation mismatch'])
        for sid, row in records(data, f"short_{split}.txt"):
            key, _, part = sid.partition('_')
            if groups.get(key) != split or not part.isdecimal() or row['av_num'] != meetings[key]['av_num']:
                raise ValueError(f"Orphan segment {split}/{sid}")
            m = meetings[key]
            j = int(part)
            ends = m['eos_index']
            if j >= len(ends):
                warnings.append([sid, 'unexpected segment'])
                continue
            segments[sid] = True
            start = ends[j-1]+1 if j else 0
            if any(row.get(k) != m[k][start:ends[j]+1] for k in ('context', 'speaker')):
                warnings.append([sid, 'segment alignment'])
            if not row.get('agenda') or not row.get('discussion'):
                warnings.append([sid, 'missing reference'])
    if groups.keys() != meetings.keys():
        raise ValueError("Missing split assignment")
    for key, m in meetings.items():
        for j in range(len(m['eos_index'])):
            sid = f'{key}_{j}'
            if sid not in segments:
                warnings.append([sid, 'missing segment'])
    near = [[a, b] for a in groups for b in groups if a < b and groups[a] != groups[b]
            and hashes[a] and hashes[b]
            and len(hashes[a] & hashes[b]) >= .8 * min(len(hashes[a]), len(hashes[b]))]
    return meetings, groups, dict(
        splits={s: sum(v == s for v in groups.values()) for s in SPLITS},
        near_duplicates=near, warnings=warnings, segments=len(segments),
        sha256={k: digest(data[k]) for k in FILES}, converter='v1',
    )


def render(m):
    parts, spans, offset = [], [], 0
    for i, (speaker, turn) in enumerate(zip(m['speaker'], m['context'], strict=True)):
        header = f"## 发言 {i} · 说话人 {speaker}\n\n"
        text = ''.join(turn)
        start = offset + len(header)
        spans.append(dict(utterance=i, speaker=speaker, start=start, end=start+len(text)))
        parts.extend([header, text, '\n\n'])
        offset = start + len(text) + 2
    return ''.join(parts), spans


def write_lines(path, rows):
    path.write_text(''.join(json.dumps(r, ensure_ascii=False, sort_keys=True)+'\n' for r in rows),
                    encoding='utf-8')


def prepare(source, dest, smoke=False):
    meetings, groups, report = audit(read_inputs(source))
    if report['sha256'][FILES[0]] != CONTEXT_SHA:
        raise ValueError("Transcript release changed. Revalidate evidence offsets before publishing.")
    ids = ['60', '102', '224'] if smoke else sorted((k for k in groups if groups[k]=='dev'), key=int)
    if not ids or any(groups[k] != 'dev' for k in ids) or report['near_duplicates']:
        raise ValueError("Check development split and near duplicates")
    report.update(selected=ids, questions=0)
    dest = dest.resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / 'release'
        ref = stage / 'references'
        ref.mkdir(parents=True)
        manifest, questions = [], []
        for key in ids:
            m = meetings[key]
            text, spans = render(m)
            rel = Path('corpus') / f'vcsum-{key}' / 'transcript.md'
            (stage / rel).parent.mkdir(parents=True)
            (stage / rel).write_text(text, encoding='utf-8')
            fname = (dest / rel).relative_to(Path.cwd().resolve()).as_posix()
            manifest.append(dict(id=key, av_num=m['av_num'], split=groups[key], path=fname,
                                 sha256=digest(text.encode()), spans=spans))
            for qid, (mid, turn, a, b, question) in enumerate(QUESTIONS, 1):
                if str(mid) != key:
                    continue
                start = spans[turn]['start']
                if start+b > spans[turn]['end']:
                    raise ValueError(f"Invalid evidence {qid}")
                evidence = dict(file_path=fname, text=text[start+a:start+b], relevance=1,
                                utterance=turn, start=start+a, end=start+b)
                questions.append(dict(id=f'zh{qid:02d}', question=question, relevant_sources=[evidence]))
        report['questions'] = len(questions)
        write_lines(stage / 'manifest.jsonl', manifest)
        write_lines(ref / 'retrieval_dev.jsonl', questions)
        write_lines(stage / 'audit.json', [report])
        if dest.exists():
            def snapshot(folder):
                return {p.relative_to(folder): digest(p.read_bytes()) for p in folder.rglob('*') if p.is_file()}
            if snapshot(stage) != snapshot(dest):
                raise ValueError(f"Existing release differs. Choose a new --output: {dest}")
        else:
            stage.rename(dest)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=Path('data/raw/vcsum'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--smoke', action='store_true')
    args = parser.parse_args()
    output = args.output or Path('data/processed/vcsum') / ('smoke' if args.smoke else 'v1')
    report = prepare(args.input, output, args.smoke)
    print(output, report['splits'], 'selected', len(report['selected']),
          'issues', len(report['warnings']), 'questions', report['questions'])
