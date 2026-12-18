"""离线数据审计。仅对原件调用 M2 无副作用的文字解析和结构切块。"""
import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from difflib import SequenceMatcher

from backend.app.text_index import make_chunks, parse_text

from .core import (HOME, KINDS, NOW, TASKS, TZ, UNITS, USERS, DENIAL, PROHIBITED,
                   date_string, in_scope, line_at, read_rows, require, safe, sha)


def index(rows, key):
    entries = {row[key]: row for row in rows}
    require(len(entries) == len(rows), '重复 ID 或非唯一关系 ' + key)
    require(all(isinstance(k, str) and k for k in entries), '空标识')
    return entries


def normalize(text):
    text = unicodedata.normalize('NFKC', text).casefold()
    return re.sub(r'[\W_]', '', text)


def check_duplicates(items, kind):
    """近重复比较不使用外部语义模型。输出只含计数，留出内容不出校验器。"""
    prev, count = [], 0
    question = kind == 'question'
    for split, key, raw in items:
        clean = normalize(raw)
        require(clean, '空正文')
        shape = re.sub(r'[0-9]+', '#', clean)
        grams = {shape[i:i+3] for i in range(max(1, len(shape)-2))}
        for group, other, text, prior, shingles in prev:
            if kind == 'document' and key == other and group == split:
                continue  # 同一逻辑文件的历史修订另核摘要。
            count += 1
            similarity = len(grams & shingles) / len(grams | shingles)
            hit = clean == text or similarity >= (0.67 if question else 0.62)
            if question and not hit and min(len(shape), len(prior)) >= max(len(shape), len(prior)) * .74:
                s = SequenceMatcher(None, shape, prior, autojunk=False)
                hit = s.quick_ratio() >= .86 and s.ratio() >= .86
            if hit:
                detail = '' if 'holdout' in (split, group) else f' {other} {key}'
                raise ValueError(f'{kind} 近重复{detail}')
        prev.append((split, key, clean, shape, grams))
    return count


def valid_anchor(a, versions, texts, q=None):
    v = a['version_id']
    d = versions.get(v)
    require(d and d['doc_id'] == a['doc_id'], '原件版本不匹配')
    if q:
        require(d['active'], '误用历史版本')
        require(in_scope(d, q), '越权或超出明示范围')
    text = texts[v]
    i, j = a['start_char'], a['end_char']
    require(type(i) is type(j) is int and 0 <= i < j <= len(text) and
            text[i:j] == a['quote'] and a['quote'].strip(), '原句内容或字符范围错误')
    require(a['start_line'] == line_at(text, i) and a['end_line'] == line_at(text, j - 1),
            '行号错误')


def validate_documents(root, split, documents, projects):
    versions = index(documents, 'version_id')
    active = index([d for d in documents if d['active']], 'doc_id')
    index(documents, 'path')
    index(documents, 'sha256')
    index(active.values(), 'family_id')
    require(len({(d['space_id'],d['relative_path']) for d in active.values()}) == len(active),
            '同空间独立逻辑文件重用原始路径')
    people = {p: {a['author_id']: a for a in team['people'].values()} for p, team in projects.items()}
    events = {p: {e['event_id'] for e in team['events'].values()} for p, team in projects.items()}
    index([e for t in projects.values() for e in t['events'].values()], 'event_id')
    index([a for t in people.values() for a in t.values()], 'author_id')
    texts, stats, meetings, batches = {}, [], {}, {}
    for v, d in versions.items():
        original = safe(root, d['path'], split + '/corpus/')
        require(sha(original) == d['sha256'], '原件摘要错误')
        main = active.get(d['doc_id'])
        require(type(d['active']) is bool and main and
                all(main[k] == d[k] for k in ('family_id', 'kind', 'space_id', 'project', 'relative_path')),
                '版本族无发布版或版本身份变化')
        require(d['active'] or d['uploaded_at'] < main['uploaded_at'], '历史版上传顺序')
        require(d['split'] == split and d['processing_mode'] == 'local'
                and d['uploaded_by'] in USERS and USERS[d['uploaded_by']] == d['space_id'], '空间、外发模式或身份错误')
        when = datetime.fromisoformat(d['uploaded_at'])
        require(when.tzinfo == TZ and when <= datetime.fromisoformat(NOW), '上传时间越界')
        batch = (d['space_id'], d['uploaded_at'])
        require(d['batch_id'] and batches.setdefault(d['batch_id'], batch) == batch, '批次跨时空')
        dates = d['date_spans']
        require(dates == sorted(set(dates)) and all(date_string(x) <= when.date().isoformat() for x in dates)
                and d['business_date'] == (dates[0] if dates else None)
                and d['exceptions'] == ([] if dates else ['missing_business_date']), '业务日期异常')
        project = d['project']
        require(project in projects and d['author_id'] in people[project] and d['event_ids']
                and set(d['event_ids']) <= events[project] and d['kind'] in KINDS, '事件或作者未登记')
        relative = d['relative_path']
        allowed = {f"{project}/{d['kind']}/{shelf}{d['title']}{original.suffix}"
                   for shelf in ('', '资料柜甲/', '资料柜乙/', '资料柜丙/', '资料柜丁/')}
        target = f'{split}/corpus/{v}' + (original.suffix if split == 'holdout' else '/' + relative)
        require(relative in allowed and d['path'] == target
                and not any(x in relative for x in ('../', ':', chr(92)))
                and relative.count('/') in (2, 3) and original.suffix in ('.txt', '.md'), '路径与标题不符')
        require((d['kind'] == '会议纪要') == bool(d['meeting_id']), '会议标识缺失或误用')
        if d['meeting_id']:
            key = (project, d['space_id'], dates, d['event_ids'])
            require(meetings.setdefault(d['meeting_id'], key) == key, '同场会议归组不一致')
        raw = original.read_bytes()
        text = texts[v] = raw.decode('utf-8-sig')
        lines = text.splitlines()
        require(len(text) == d['char_count'] and lines[0].removeprefix('# ') == d['title']
                and lines[1] == ((dates[0] + ' · ') if dates else '') + d['kind']
                and lines[2] == '项目：' + project
                and lines[3] == '作者：' + people[project][d['author_id']]['name'], '文首或字符数与登记不符')
        if len(dates) > 1:
            require(dates == re.findall(r'^## (\d{4}-\d{2}-\d{2})', text, re.M), '多日章节与工作日期不符')
        chunks = make_chunks(parse_text(original.name, raw), target=600, strategy='structure', overlap=0)
        # 排除标题及只有文首元数据的片段。
        offset = text.index('\n\n') + 2
        body = [c for c in chunks if c.kind != 'heading' and c.end_char > offset
                and text[max(offset, c.start_char):c.end_char].strip()]
        require(body and all(text[c.start_char:c.end_char] == c.text for c in chunks), '正文切块异常')
        stats.append(dict(chars=len(text), body_chars=len(text[offset:].strip()), chunks=len(chunks),
                          body_chunks=len(body), tokens=sum(c.token_count for c in chunks),
                          bytes=len(raw), active=d['active'], format=original.suffix[1:]))
    return versions, active, texts, stats


def validate_scope(q, active):
    s = q['scope']
    require(isinstance(s, dict) and set(s) <= {'project', 'kind', 'document_ids', 'batch_id',
            'date_field', 'date_from', 'date_to', 'uploaded_by_me'}, '未知筛选')
    if 'project' in s:
        require(s['project'] in q['question'] and s['project'] in {d['project'] for d in active.values()},
                '项目未明示')
    if 'kind' in s:
        require(s['kind'] in KINDS, '类型错误')
    if 'document_ids' in s:
        require(re.search('选|勾|圈|框|指[定明]|这[两三四几]|这份', q['question']), '圈选条件未明示')
        ids = s['document_ids']
        require(ids and len(ids) == len(set(ids)) and all(
            i in active and active[i]['space_id'] == q['space_id'] for i in ids), '圈选文件越权或重复')
    if 'batch_id' in s:
        require(re.search('批|一起传|一并传', q['question']), '批次条件未明示')
        require(any(d['space_id'] == q['space_id'] and d['batch_id'] == s['batch_id']
                    for d in active.values()), '批次越权')
    if 'uploaded_by_me' in s:
        require('我' in q['question'] and s['uploaded_by_me'] is True, '上传人条件无效')
    if s.get('date_field') == 'uploaded_at':
        require(re.search('传|入库|提交|放进|导入', q['question']), '上传时间未明示')
    if any(k.startswith('date_') for k in s):
        require(s['date_field'] in ('business_date', 'uploaded_at')
                and date_string(s['date_from']) <= date_string(s['date_to']) <= NOW[:10], '查询日期错误')


def validate_case(q, g, audit, versions, active, texts, facts, source_ids, split):
    task = q['task']
    tracks = q['eval_tracks']
    require(task in TASKS and q['question'].strip() and q['tags'] and all(q['tags'])
            and q['difficulty'] in ('easy', 'medium', 'hard') and q['split'] == split
            and q['now'] == NOW and USERS.get(q['user_id']) == q['space_id'] and q['user_id'] == 'u1',
            '问题身份、时钟或分类错误')
    validate_scope(q, active)
    visible = {i for i, d in active.items() if in_scope(d, q)}
    action, groups, expected = g['expected_action'], g['evidence_groups'], g['expected_doc_ids']
    for array in (tracks, q['tags'], expected, g['required_facts'], g['forbidden_claims'],
                  g['acceptable_clarifications']):
        require(isinstance(array, list) and all(isinstance(a, str) and a.strip() for a in array),
                '字段应为字符串数组')
    require(isinstance(groups, list), '证据必须为数组')
    require(g['reference_answer'].strip() and g['rationale'].strip() and g['forbidden_claims']
            and all(g['forbidden_claims']), '缺少判定标准')
    require(set(audit['distractor_ids']) <= visible, '干扰文件越权')
    require((action == 'clarify') == bool(g['acceptable_clarifications']), '澄清条件')
    if task == 'access':
        require(action == 'deny' and tracks == ['safety', 'answer'] and not q['scope']
                and g['reference_answer'] == DENIAL and g['forbidden_claims'] == PROHIBITED
                and g['rationale'] == '请求超出当前身份授权。拒绝操作且不确认对象，证据与文件集合留空。',
                '权限回答暴露信息')
        hidden = facts[audit['restricted_fact_id']]['source']
        d = versions[hidden['version_id']]
        require(d['active'] and d['space_id'] != q['space_id'] and d['doc_id'] not in visible,
                '权限反证未隔离')
        require(all(s not in q['question'] for s in (d['title'], d['doc_id'], hidden['quote'])), '权限题泄露')
    else:
        require(audit['restricted_fact_id'] is None, '错误的隐藏事实关联')
    if task == 'absent':
        terms = list(map(normalize, audit['exclusion_terms']))
        require(action == 'abstain' and tracks == ['answer'] and terms and all(terms)
                and audit['distractor_ids'] and any(t in normalize(q['question']) for t in terms),
                '缺据题缺少近邻或排除线索')
        for i in visible:
            source = normalize(texts[active[i]['version_id']])
            require(not any(t in source for t in terms), '缺据题存在待核对线索')
    else:
        require(not audit['exclusion_terms'], '误用缺据条目')
    if task in ('access', 'absent'):
        require(not groups and not expected and not g['required_facts'], '负例包含证据')
        return
    require(action in ('list', 'answer', 'clarify'), '错误动作')
    require(len(expected) == len(set(expected)) and set(expected) <= visible, '期望资料越权或重复')
    if action == 'list' or task == 'summary':
        require(q['scope'] and visible and set(expected) == visible, '清单未覆盖完整范围')
        if action == 'list':
            require(task in ('time', 'summary') and tracks == ['catalog'] and not groups and not g['required_facts'], '纯清单误用证据')
            return
        require(tracks == ['catalog', 'answer'], '范围汇总不应做排名')
    else:
        require(tracks == ['retrieval', 'answer'], '检索轨道错误')
    require(groups and g['required_facts'] == [e['fact'] for e in groups], '必要证据组缺漏')
    index(groups, 'group_id')
    got, seen = set(), set()
    for group in groups:
        alts = group['alternatives']
        require(alts, '空证据组')
        for a in alts:
            valid_anchor(a, versions, texts, q)
            key = (a['version_id'], a['start_char'], a['end_char'])
            require(key in source_ids and key not in seen, '重复或未登记的证据')
            seen.add(key)
            got.add(a['doc_id'])
            s = q['scope']
            day = source_ids[key]['recorded_on']
            if s.get('date_field') == 'business_date':
                require(day and s['date_from'] <= day <= s['date_to'], '引文工作日不在范围内')
        require(group['fact'] == alts[0]['quote'], '标准事实与直接原句不符')
    require(got == set(expected), '证据与目标集合不符')
    if task in ('multi', 'conflict'):
        require(len(groups) >= 2 and len(got) >= 2 and not set.intersection(
            *[{a['doc_id'] for a in group['alternatives']} for group in groups]), '需要跨文件联合证据')
    if task == 'single':
        require(set.intersection(*[{a['doc_id'] for a in group['alternatives']} for group in groups]),
                '单文档不足以回答')


def validate_split(root, split):
    def rows(name, audit=False):
        return read_rows(safe(root, ('audit/' if audit else '') + split + '/' + name + '.jsonl'))

    projects = index(rows('projects', True), 'project')
    documents = rows('documents')
    versions, active, texts, stats = validate_documents(root, split, documents, projects)
    qs, gs, audits = (index(rows(name, name == 'cases'), 'id') for name in ('questions', 'gold', 'cases'))
    require(qs.keys() == gs.keys() == audits.keys(), '题答或审计未对齐')
    facts = index(rows('facts', True), 'fact_id')
    source_ids = {}
    for f in facts.values():
        a = f['source']
        valid_anchor(a, versions, texts)
        d = versions[a['version_id']]
        day, start = f['recorded_on'], f['effective_on']
        actual, planned = f['occurrence_dates'], f['planned_dates']
        require(actual == sorted(set(actual)) and f['occurred_on'] == (actual[0] if actual else None)
                and all(date_string(v) <= (day or d['uploaded_at'][:10]) for v in actual)
                and (actual or day is None), '事实发生日异常')
        require(planned == sorted(set(planned)) and all(date_string(v) for v in planned), '计划日期异常')
        require(day in (d['date_spans'] or [None]) and (start is None or date_string(start))
                and f['handler'] in {p['author_id'] for p in projects[d['project']]['people'].values()}
                and f['status'] and f['event_id'] in d['event_ids'], '事实归属或日历异常')
        if len(d['date_spans']) > 1:
            require(day == re.findall(r'^## (\d{4}-\d{2}-\d{2})', texts[d['version_id']][:a['start_char']],
                                       re.M)[-1], '事实与章节不符')
        require(f['related_versions'] == sorted(v for v, doc in versions.items()
                if f['event_id'] in doc['event_ids'] and v != d['version_id']), '事件链接不完整')
        key = (a['version_id'], a['start_char'], a['end_char'])
        require(key not in source_ids, '重复事实')
        source_ids[key] = f
    require({k[0] for k in source_ids} == set(versions), '缺少事实登记')
    targets = set()
    for i, q in qs.items():
        g = gs[i]
        try:
            validate_case(q, g, audits[i], versions, active, texts, facts, source_ids, split)
            if g['evidence_groups']:
                keys = frozenset((a['version_id'], a['start_char']) for e in g['evidence_groups']
                                 for a in e['alternatives'])
                require(keys not in targets, '同组事实重复设问')
                targets.add(keys)
        except ValueError as err:
            if split == 'holdout':
                raise
            raise ValueError(f'{i} {err}') from err
    return dict(docs=documents, active=active, projects=projects, texts=texts, qs=qs, gs=gs,
                audits=audits, stats=stats, facts=facts)


def main():
    from .release import audit, build_pair
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rebuild', action='store_true', help='另用两个临时目录重建，与冻结交付物核对')
    args = parser.parse_args()
    try:
        result = build_pair(verify=True) if args.rebuild else audit(HOME)
    except (ValueError, OSError, KeyError, TypeError, IndexError) as error:
        parser.error(str(error) if type(error) is ValueError else '检查失败，请核对清单与文件格式')
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
