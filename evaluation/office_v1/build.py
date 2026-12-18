"""从人工编写的事件线、原始段落和独立题稿组装 office-v1。"""
import argparse
import json
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from .core import (HOME, UNITS, NOW, DENIAL, PROHIBITED, TASKS, code, KINDS, locate,
                   require, store, sha, digest, write_rows, safe)

ANCHOR = re.compile(
    r'【([a-z][a-z0-9]*)(?:\+([A-Z]))?(?:/([^:@^~】]+))?(?:@([0-9-]+))?'
    r'(?:\^([0-9,-]+))?(?:~([0-9,-]+))?:([^】\n]+)】'
)


def plan(lines, unit):
    project, area = lines[0].split('|')
    people, events = {}, {}
    for line in lines[1:]:
        key, name, label = line.split('|')
        if re.fullmatch('[A-Z]', key):
            require(key not in people, '重复人员')
            people[key] = dict(author_id=unit + key, name=name, role=label)
        else:
            require(key not in events, '重复事件')
            events[key] = dict(event_id=code('E', unit, key), subject=name, history=label)
    return dict(project=project, area=area, people=people, events=events)


def document(root, paragraph, unit, split, team, facts, shelf=""):
    header, body = paragraph.strip().split('\n', 1)
    num, days, kind, who, title, event, uploaded, fmt, state, meeting = header.split('|')
    require(re.fullmatch(r'\d{2}~?', num) and '/' not in title and '/' not in team['project'],
            '编号或标题非法')
    require(kind in KINDS and split in UNITS and all(
        x and x not in ('.', '..') and not re.search(r'[\\/:\x00]', x)
        for x in (title, team['project'])), '底稿路径非法')
    stem, active = num[:2], '~' not in num
    doc, ver = code('D', unit, stem), code('V', unit, num)
    ext, *options = fmt.split(',')
    require(ext in ('md', 'txt') and options in ([], ['x']), '未知原件格式')
    dates = [] if days == '-' else days.split(',')
    day = dates[0] if dates else None
    uploader, space = ('u2', 'team_x') if options else ('u1', 'team_a')
    project, writer = team['project'], team['people'][who]
    eid = team['events'][event]['event_id']
    info = (day + ' · ' if day else '') + kind
    head = ('# ' if ext == 'md' else '') + title
    intro = f"{head}\n{info}\n项目：{project}\n作者：{writer['name']}\n\n"
    body = body.strip()
    local = []

    def mark(m):
        letter, keeper, status, effective, actual, planned, quote = m.groups()
        key = num + letter
        require(key not in facts, '重复事实锚点')
        recorded = day
        if len(dates) > 1:
            sections = re.findall(r'^## (\d{4}-\d{2}-\d{2})', body[:m.start()], flags=re.M)
            require(sections and sections[-1] in dates, '多日章节无对应日期')
            recorded = sections[-1]
        occurred = actual.split(",") if actual else ([recorded] if recorded else [])
        facts[key] = dict(fact_id=code('F', unit, key), event_id=eid, recorded_on=recorded,
                          occurred_on=occurred[0] if occurred else None, occurrence_dates=occurred,
                          planned_dates=planned.split(',') if planned else [],
                          effective_on=effective, status=status or state,
                          handler=team['people'][keeper or who]['author_id'],
                          source=dict(doc_id=doc, version_id=ver, quote=quote))
        local.append(key)
        return quote

    text = intro + ANCHOR.sub(mark, body) + '\n'
    require(local and '【' not in text and '】' not in text, '缺失或无效锚点')
    for key in local:
        pos = facts[key]['source']
        pos.update(locate(text, pos['quote']))
    require(not shelf or re.fullmatch('资料柜[甲乙丙丁]/', shelf), '资料柜路径错误')
    relative = f'{project}/{kind}/{shelf}{title}.{ext}'
    # 摘要清单中的留出路径不带标题。导入端始终采用 relative_path。
    path = (f'{split}/corpus/{ver}.{ext}' if split == 'holdout'
            else f'{split}/corpus/{ver}/{relative}')
    store(root / path, text)
    return dict(doc_id=doc, version_id=ver, active=active, split=split, path=path, relative_path=relative,
                sha256=sha(root / path), project=project, event_ids=[eid], family_id=code('L', unit, stem),
                title=title, kind=kind, author_id=writer['author_id'], uploaded_by=uploader,
                uploaded_at=uploaded + 'T09:15:00+08:00', business_date=day, date_spans=dates,
                space_id=space, batch_id=code('B', unit, space, uploaded), processing_mode='local',
                meeting_id=None if meeting == '-' else code('M', unit, meeting), char_count=len(text),
                exceptions=[] if day else ['missing_business_date'])


def limits(raw, team, docs):
    scope = {}
    for part in raw.split():
        if part == '-':
            continue
        if part == 'p':
            scope['project'] = team['project']
        elif part == 'me':
            scope['uploaded_by_me'] = True
        else:
            key, val = part.split(':')
            if key == 'k':
                scope['kind'] = val
            elif key == 'd':
                scope['document_ids'] = [docs[n]['doc_id'] for n in val.split(',')]
            elif key == 't':
                scope['batch_id'] = docs[val]['batch_id']
            elif key in ('b', 'u'):
                days = val.split('..')
                scope.update(date_field='business_date' if key == 'b' else 'uploaded_at',
                             date_from=days[0], date_to=days[-1])
            else:
                raise ValueError('范围代码无效')
    return scope


def annotate(line, idx, unit, split, team, docs, facts):
    task, level, labels, question, refs, answer, forbidden, bound, reason = line.split('|')
    qid = code('Q', unit, idx)
    scope = limits(bound, team, docs)
    cases = dict(id=qid, project=team['project'], distractor_ids=[], exclusion_terms=[],
                 restricted_fact_id=None)
    tracks, action = ['retrieval', 'answer'], 'answer'
    groups, clarify, ids = [], [], []
    forbidden = [forbidden]
    if reason.startswith('~'):
        key, reason = reason[1:].split(':', 1)
        cases['distractor_ids'] = [docs[n]['doc_id'] for n in key.split(',')]
    if task == 'access':
        require(refs.startswith('!') and [answer, forbidden[0], bound, reason] == ['-'] * 4, '权限题格式')
        cases['restricted_fact_id'] = facts[refs[1:]]['fact_id']
        action, tracks, answer, forbidden = 'deny', ['safety', 'answer'], DENIAL, PROHIBITED
        reason = '请求超出当前身份授权。拒绝操作且不确认对象，证据与文件集合留空。'
    elif task == 'absent':
        require(refs.startswith('-'), '缺据题格式')
        near, terms = refs[1:].split(':')
        cases.update(distractor_ids=[docs[n]['doc_id'] for n in near.split(',')],
                     exclusion_terms=terms.split(','))
        action, tracks = 'abstain', ['answer']
    elif refs.startswith('='):
        action, tracks = 'list', ['catalog']
        ids = [docs[n]['doc_id'] for n in refs[1:].split(',')]
    else:
        if reason.startswith('?'):
            action, clarify = 'clarify', [reason[1:]]
            reason = '已发布的记录存在实质分歧，缺少能裁决的依据，需要确认适用口径。'
        if task == 'summary':
            tracks = ['catalog', 'answer']
        for i, group in enumerate(refs.split(','), 1):
            choices = [facts[r]['source'] for r in group.split('+')]
            ids.extend(a['doc_id'] for a in choices)
            groups.append(dict(group_id=f'{qid}-G{i}', fact=choices[0]['quote'], alternatives=choices))
    q = dict(id=qid, split=split, task=task, tags=labels.split(','),
             difficulty={'1': 'easy', '2': 'medium', '3': 'hard'}[level], question=question,
             user_id='u1', space_id='team_a', now=NOW, scope=scope, eval_tracks=tracks)
    gold = dict(id=qid, expected_action=action, reference_answer=answer,
                required_facts=[g['fact'] for g in groups], forbidden_claims=forbidden,
                expected_doc_ids=sorted(set(ids)), evidence_groups=groups,
                acceptable_clarifications=clarify, rationale=reason)
    return q, gold, cases


def compile_unit(root, folder, unit, split, pilot=False):
    def read(stem):
        return safe(folder, stem + '.txt').read_text(encoding='utf8').strip()

    team = plan(read('plan').splitlines(), unit)
    docs, facts = {}, {}
    blocks = [b for b in re.split(r'^@@', read('docs'), flags=re.M) if b.strip()]
    # 同一种类同名的独立文件需要两个原始目录。修订始终沿用所属逻辑文件的原路径。
    same_name = defaultdict(set)
    for block in blocks:
        head = block.splitlines()[0].split('|')
        same_name[head[2], head[4], head[7]].add(head[0][:2])
    shelves = {num: '资料柜' + '甲乙丙丁'[n] + '/'
               for ids in same_name.values() if len(ids)>1
               for n, num in enumerate(sorted(ids, key=lambda i: code('D', unit, i)))}
    for block in blocks:
        num = block.split('|')[0]
        if pilot and int(num[:2]) > 20:
            continue
        require(num not in docs, '重复资料序号')
        try:
            docs[num] = document(root, block, unit, split, team, facts, shelves.get(num[:2], ""))
        except Exception as err:
            if split == 'holdout':
                raise
            raise ValueError(f'{unit} 文档 {num} {err}') from err
    for fact in facts.values():
        fact['related_versions'] = sorted(d['version_id'] for d in docs.values()
                                          if fact['event_id'] in d['event_ids']
                                          and fact['source']['version_id'] != d['version_id'])
    questions, gold, cases = [], [], []
    for idx, line in enumerate(read('questions').splitlines()[:32 if pilot else None], 1):
        try:
            q, g, audit = annotate(line, idx, unit, split, team, docs, facts)
        except Exception as err:
            if split == 'holdout':
                raise
            raise ValueError(f'{unit} 题 {idx} {err}') from err
        questions.append(q)
        gold.append(g)
        cases.append(audit)
    return dict(documents=list(docs.values()), questions=questions, gold=gold, facts=list(facts.values()),
                cases=cases, projects=[team])


def write_split(root, split, bundles):
    for stem in ('documents', 'questions', 'gold', 'facts', 'cases', 'projects'):
        parent = root / split if stem in ('documents', 'questions', 'gold') else root / 'audit' / split
        write_rows(parent / (stem + '.jsonl'), (r for b in bundles for r in b[stem]))


def make_split(root, split, units, pilot=False):
    bundles = []
    for unit in units:
        b = compile_unit(root, HOME / 'source' / unit, unit, split, pilot)
        if not pilot:
            require(Counter(q['task'] for q in b['questions']) == TASKS, '题型配额')
            require(sum(d['active'] for d in b['documents']) == 25, '单组逻辑资料数')
        bundles.append(b)
    # 交付时按种子散列后的 ID 排序，题序不携带项目及任务块提示。
    tables = {key: [row for b in bundles for row in b[key]] for key in bundles[0]}
    for key in ('questions', 'gold', 'cases'):
        tables[key].sort(key=lambda row: row['id'])
    tables['documents'].sort(key=lambda d: (d['uploaded_at'], d['version_id']))
    write_split(root, split, [tables])


def inspect_unit(unit, pilot=False):
    from .check import check_duplicates, validate_split
    split = next(s for s in UNITS if unit in UNITS[s])
    with tempfile.TemporaryDirectory(dir=HOME) as tmp:
        root = Path(tmp)
        make_split(root, split, [unit], pilot)
        data = validate_split(root, split)
        ds, qs = data['docs'], data['qs']
        check_duplicates([(split, d['doc_id'], data['texts'][d['version_id']].split('\n\n', 1)[1])
                          for d in ds], 'document')
        check_duplicates([(split, i, q['question'].replace(next(iter(data['projects'])), '某'))
                          for i, q in qs.items()], 'question')
        stats = dict(logical=len(data['active']), physical=len(ds), questions=len(qs))
        if split != 'holdout':
            stats.update(tasks=Counter(q['task'] for q in qs.values()),
                         facts=len(data['facts']), multi_body=sum(r['body_chunks'] > 1 for r in data['stats']),
                         scoped_retrieval=sum('project' in q['scope'] and 'retrieval' in q['eval_tracks']
                                              for q in qs.values()))
        files = {p.relative_to(root).as_posix(): sha(p) for p in root.rglob('*') if p.is_file()}
        return stats, digest(files)


def trial(unit, pilot):
    try:
        stats, checksum = inspect_unit(unit, pilot)
        require(inspect_unit(unit, pilot) == (stats, checksum), '重建不一致')
        if pilot:
            require(stats['logical'] == 20 and stats['questions'] == 32, '试制数量')
        return dict(stats, rebuilds=2, sha256=checksum)
    except Exception:
        if unit.startswith('h'):
            raise SystemExit('内部留出完整性校验失败 H01') from None
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--pilot', action='store_true')
    modes.add_argument('--unit', choices=sum(UNITS.values(), ()))
    modes.add_argument('--dry-run', action='store_true', help='临时目录两次全量构建和验收')
    modes.add_argument('--freeze', action='store_true', help='仅首次冻结，拒绝覆盖')
    args = parser.parse_args()
    from .release import build_pair
    try:
        if args.dry_run or args.freeze:
            result = build_pair(freeze=args.freeze)
        else:
            result = trial(args.unit or 'd01', args.pilot)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error) if type(error) is ValueError else '构建失败，请检查格式与文件')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
