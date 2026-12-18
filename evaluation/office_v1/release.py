"""验收整体配额、覆盖、语料快照和冻结摘要。只向 stdout 返回聚合结果。"""
import json
import math
import re
import tempfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from . import pressure
from .check import validate_split, check_duplicates, index
from .core import (HOME, NOW, SEED, VERSION, UNITS, TASKS, KINDS, digest, require, safe, sha,
                   write_json, write_rows, read_rows)

GENERATOR = 'office-builder-1.0.0'
OUTPUTS = (*UNITS, 'audit', 'scale', 'manifest.json', 'sha256.json')
GENERATORS = ('__init__.py', 'build.py', 'core.py', 'check.py', 'release.py', 'pressure.py',
              'score.py', 'test_integrity.py', 'test_pressure.py', 'test_score.py', 'test_release.py',
              'AUTHORING.md', 'README.md', 'SCORING.md', 'SCALE.md')
RISKS = {'conflict', 'access', 'absent'}


@contextmanager
def private_stage(stage):
    """未知异常也不会将内部留出正文、路径或逐题编号写入常规日志。"""
    try:
        yield
    except Exception:
        raise ValueError(f'内部留出完整性检查失败 H{stage}') from None


def manifest(root, sets):
    corpus = {d['version_id']: digest(d) for data in sets.values() for d in data['docs']}
    splits = {}
    for name, data in sets.items():
        splits[name] = {
            'path': name, 'documents': name + '/documents.jsonl', 'corpus': name + '/corpus/',
            'questions': name + '/questions.jsonl', 'gold': name + '/gold.jsonl',
            'logical_count': len(data['active']), 'physical_count': len(data['docs']),
            'question_count': len(data['qs']), 'documents_sha256': sha(root / name / 'documents.jsonl'),
        }
    return dict(version=VERSION, generator_version=GENERATOR, seed=SEED, now=NOW,
                timezone='Asia/Shanghai', snapshot_id='sha256:' + digest(corpus), splits=splits,
                scale='scale/manifest.json', checksums='sha256.json', status='frozen',
                processing_mode='local', review='pending_independent_human_review',
                rules={'partition': '项目、事件、版本族先分组。同名独立资料保留，历史修订不重复计数。',
                       'import': '只读所属划分 documents 白名单的原件。按身份和已发布版本隔离。',
                       'clock': '工作日与上传日独立。上海时间，日期两端均包含在内。',
                       'evidence': '原件去 UTF-8 BOM，保留换行。行号从1起双闭，字符从0起左闭右开。组间 AND，组内 OR。',
                       'holdout': '内部留出封存，仅离线完整性检查，不参与调参或常规评分。'})


def tree(base, name):
    """仅枚举受控交付目录以核对摘要与多余文件，业务导入不使用这个函数。"""
    folder = base / name
    require(folder.is_dir() and not folder.is_symlink(), '缺少目录或目录为链接')
    files = set()
    for p in folder.rglob('*'):
        require(not p.is_symlink(), '冻结目录出现链接')
        if p.name == '.DS_Store' and p.is_file():
            continue
        if not p.is_dir():
            require(p.is_file(), '不是普通文件')
            files.add(p.relative_to(base).as_posix())
    return files


def checksums(root):
    sources = tree(HOME, 'source')
    expected = {f'source/{u}/{s}.txt' for units in UNITS.values() for u in units
                for s in ('plan', 'docs', 'questions')}
    expected.update(f'source/pressure/{u}{suffix}.txt' for u in UNITS['dev']
                    for suffix in ('', '-targets'))
    require(sources == expected, '规范底稿清单不符')
    result = {n: sha(safe(HOME, n)) for n in sorted(sources.union(GENERATORS))}
    paths = {'manifest.json'}
    for name in (*UNITS, 'scale', 'audit'):
        paths.update(tree(root, name))
    for n in sorted(paths):
        result[n] = sha(safe(root, n))
    return result


def validate_global(root, sets):
    """对所有划分一起做排他性和近重复检查。"""
    docs = [d for data in sets.values() for d in data['docs']]
    acts = [d for d in docs if d['active']]
    questions = [q for data in sets.values() for q in data['qs'].values()]
    teams = [p for data in sets.values() for p in data['projects'].values()]
    people = [p for team in teams for p in team['people'].values()]
    index(docs, 'version_id')
    index(docs, 'sha256')
    index(acts, 'doc_id')
    index(acts, 'family_id')
    index(questions, 'id')
    index(teams, 'project')
    index(people, 'name')
    index(people, 'author_id')
    index([e for team in teams for e in team['events'].values()], 'event_id')
    index([f for data in sets.values() for f in data['facts'].values()], 'fact_id')
    index([g for data in sets.values() for row in data['gs'].values()
           for g in row['evidence_groups']], 'group_id')
    require(10 <= len(teams) <= 15 and 20 <= len(people) <= 30, '作者或项目配额未满足')
    require(Counter(d['kind'] for d in acts) == KINDS, '主语料体裁配额错误')
    require(len(docs) > len(acts) and len(acts) == 250 and len(questions) == 400, '主语料或题量不符')
    dates = [date.fromisoformat(day) for d in acts for day in d['date_spans']]
    require(182 <= (max(dates) - min(dates)).days <= 366 and min(dates).year != max(dates).year,
            '覆盖月份或年份不足')
    unique = defaultdict(set)
    bodies, texts = [], []
    for name, data in sets.items():
        n = len(UNITS[name])
        require(len(data['projects']) == n and len(data['active']) == 25 * n, '划分语料数量')
        require(Counter(q['task'] for q in data['qs'].values()) == {k: v*n for k, v in TASKS.items()},
                '任务与划分联合配额')
        own = set(data['projects'])
        foreign = {t['project'] for t in teams} - own
        ds = list(data['active'].values())
        require({d['space_id'] for d in ds} == {'team_a', 'team_x'} and
                any(d['business_date'] is None for d in ds) and any(len(d['date_spans']) > 1 for d in ds),
                '空间或日期难例缺失')
        require(any(v > 1 for v in Counter(d['meeting_id'] for d in ds if d['meeting_id']).values()),
                '缺同会多记录')
        require(any(len(e['alternatives']) > 1 for g in data['gs'].values() for e in g['evidence_groups']),
                '缺少可替代证据')
        require({'md','txt'} == {s['format'] for s in data['stats']}, '文件类型不足')
        for d in data['docs']:
            raw = data['texts'][d['version_id']]
            require(not any(p in raw for p in foreign), '跨划分项目引用')
            require(not re.search(r'office-v1|holdout|fixed|\bdev\b|[QDV]-[a-f0-9]{16}|题号|答案键',
                                  d['title'] + raw, re.I), '发现泄漏标识')
            bodies.append((name, d['doc_id'], raw.split('\n\n', 1)[1]))
            for k in ('doc_id', 'family_id', 'meeting_id', 'batch_id'):
                if d[k]:
                    unique[(k,d[k])].add(name)
        for i, q in data['qs'].items():
            require(data['audits'][i]['project'] in own, '未登记问题主题')
            require(not any(p in q['question'] for p in foreign), '跨划分问题线索')
            cleaned = q['question']
            for project in sorted(own):
                cleaned = cleaned.replace(project, '某')
            texts.append((name, i, cleaned))
        expected = {d['path'] for d in data['docs']}
        expected.update(name + '/' + stem + '.jsonl' for stem in ('questions', 'gold', 'documents'))
        require(tree(root, name) == expected, '原件与白名单不一致')
    require(all(len(s) == 1 for s in unique.values()), '标识跨划分重用')
    require(any(v > 1 for v in Counter((d['project'], d['title']) for d in acts).values()), '缺同名独立资料')
    stats = [r for data in sets.values() for r in data['stats']]
    for rows in (stats, [r for r in stats if r['active']]):
        require(sum(r['body_chunks'] >= 2 for r in rows) * 4 >= len(rows), '多正文片段比例不足')
    return dict(projects=len(teams), employees=len(people), date_from=min(dates).isoformat(),
                date_to=max(dates).isoformat(), logical=len(acts), physical=len(docs),
                questions=len(questions), kinds=dict(Counter(d['kind'] for d in acts)),
                document_pairs=check_duplicates(bodies, 'document'),
                question_pairs=check_duplicates(texts, 'question'))


def review_rows(sets):
    """每项目每题型最少抽一项，冲突、权限和无据全部列入。"""
    for name in ('dev','fixed'):
        data = sets[name]
        cells = defaultdict(list)
        for i,q in data['qs'].items():
            cells[data['audits'][i]['project'], q['task']].append(i)
        require(len(cells) == len(TASKS)*len(UNITS[name]), '分层复核覆盖不足')
        for (project, task), ids in sorted(cells.items()):
            for i in sorted(ids)[:None if task in RISKS else 1]:
                yield dict(id=i, split=name, project=project, task=task,
                           priority='all' if task in RISKS else 'sample', human_review='pending')


def distribution(rows):
    def describe(key):
        v = sorted(r[key] for r in rows)
        return dict(min=v[0], p50=v[math.ceil(.5*len(v))-1], p95=v[math.ceil(.95*len(v))-1],
                    max=v[-1], total=sum(v))
    return dict(count=len(rows), multiple_body_chunks=sum(r['body_chunks']>1 for r in rows),
                body_over_600_chars=sum(r['body_chars']>600 for r in rows),
                formats=dict(Counter(r['format'] for r in rows)),
                **{k:describe(k) for k in ('chars','body_chars','chunks','body_chunks','tokens','bytes')})


def split_stats(data):
    qs, gs = list(data['qs'].values()), data['gs']
    docs, ds = data['docs'], list(data['active'].values())
    result = dict(logical=len(ds), physical=len(docs), questions=len(qs))
    if qs[0]['split'] == 'holdout':
        return result
    groups = [g for row in gs.values() for g in row['evidence_groups']]
    m3 = [q for q in qs if 'retrieval' in q['eval_tracks']]
    result.update(facts=len(data['facts']), evidence_groups=len(groups),
                  positions=sum(len(g['alternatives']) for g in groups),
                  or_groups=sum(len(g['alternatives']) > 1 for g in groups),
                  active_team_a=sum(d['space_id']=='team_a' for d in ds),
                  tasks=Counter(q['task'] for q in qs), actions=Counter(g['expected_action'] for g in gs.values()),
                  tracks=Counter(t for q in qs for t in q['eval_tracks']),
                  m3_retrieval=len(m3), m3_unfiltered=sum(not q['scope'] for q in m3),
                  m3_by_task=Counter(q['task'] for q in m3),
                  catalog_only=sum(q['eval_tracks']==['catalog'] for q in qs),
                  summaries=sum(q['eval_tracks']==['catalog','answer'] for q in qs),
                  missing_business_date=sum(d['business_date'] is None for d in ds),
                  multiple_dates=sum(len(d['date_spans'])>1 for d in ds),
                  versions=distribution(data['stats']))
    return result


def read_all(root):
    sets = {}
    for name in UNITS:
        if name == 'holdout':
            with private_stage('02'):
                sets[name] = validate_split(root, name)
        else:
            sets[name] = validate_split(root, name)
    return sets


def audit(root, *, creating=False):
    sets = read_all(root)
    with private_stage('03'):
        stats = validate_global(root, sets)
    selected = list(review_rows(sets))
    path = root / 'audit/review.jsonl'
    expected = manifest(root, sets)
    if creating:
        write_rows(path, selected)
        write_json(root / 'manifest.json', expected)
    require(read_rows(safe(root, 'audit/review.jsonl')) == selected, '抽查清单不匹配')
    expected_audit = {'audit/review.jsonl'} | {
        f'audit/{s}/{name}.jsonl' for s in UNITS for name in ('cases', 'projects', 'facts')}
    require(tree(root, 'audit') == expected_audit, '审计目录额外文件')
    require(json.loads(safe(root, 'manifest.json').read_bytes()) == expected, '主清单与原件或规则不符')
    stats['snapshot_id'] = expected['snapshot_id']
    stats['review'] = dict(checklist=len(selected), high_priority=sum(r['task'] in RISKS for r in selected),
                           human_signoff=False)
    rows = [r for d in sets.values() for r in d['stats']]
    stats['all_versions'] = distribution(rows)
    stats['published'] = distribution([r for r in rows if r['active']])
    stats['splits'] = {s:split_stats(data) for s,data in sets.items()}
    stats['scale'] = pressure.validate(root)
    selection = {r['id'] for r in read_rows(root / 'scale/selection.jsonl')}
    stats['scale']['unfiltered'] = sum(not sets['dev']['qs'][i]['scope'] for i in selection)
    hashes = checksums(root)
    if creating:
        write_json(root / 'sha256.json', hashes)
    listing = safe(root, 'sha256.json')
    require(json.loads(listing.read_bytes()) == hashes, '冻结摘要不一致')
    stats['files_hashed'] = len(hashes)
    stats['sha256_file'] = sha(listing)
    return stats


def generate(root):
    from .build import make_split
    require(not root.is_symlink() and not any(root.iterdir()), '需要空的临时工作目录')
    for name, units in UNITS.items():
        if name == 'holdout':
            with private_stage('01'):
                make_split(root, name, units)
        else:
            make_split(root, name, units)
    pressure.build(root)
    return audit(root, creating=True)


def no_overwrite(folder):
    for name in OUTPUTS:
        target = folder / name
        require(not target.exists() and not target.is_symlink(), '已存在交付物，拒绝覆盖')


def build_pair(*, freeze=False, verify=False):
    require(not (freeze and verify), '不能同时冻结与重放')
    if freeze:
        no_overwrite(HOME)
    actual = audit(HOME) if verify else None
    with tempfile.TemporaryDirectory(dir=HOME) as t1, tempfile.TemporaryDirectory(dir=HOME) as t2:
        a,b = Path(t1), Path(t2)
        first = generate(a)
        second = generate(b)
        require(first == second, '两次重建的摘要或统计不一致')
        if verify:
            require(actual == first, '交付物和重建摘要不同')
        if freeze:
            no_overwrite(HOME)
            # 仅移入本次新生成的对象，主清单和摘要最后就位。错误时移回刚刚创建的文件。
            installed = []
            try:
                for name in OUTPUTS:
                    require(not (HOME/name).exists() and not (HOME/name).is_symlink(), '拒绝覆盖')
                    (a/name).rename(HOME/name)
                    installed.append(name)
                require(audit(HOME) == first, '发布后验收失败')
            except BaseException:
                for name in reversed(installed):
                    (HOME/name).rename(a/name)
                raise
    return dict(first, rebuilds=2, byte_identical=True, frozen_verified=verify or freeze)
