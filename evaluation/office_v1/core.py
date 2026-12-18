"""数据交换与权限范围。这里没有检索、模型调用或业务库依赖。"""
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

HOME = Path(__file__).resolve().parent
VERSION = 'office-v1'
SEED = 20261216
NOW = '2026-12-16T12:00:00+08:00'
TZ = timezone(timedelta(hours=8))
UNITS = {'dev': ('d01', 'd02', 'd03', 'd04', 'd05'), 'fixed': ('f06', 'f07', 'f08'),
         'holdout': ('h09', 'h10')}
TASKS = {'single': 8, 'multi': 8, 'time': 6, 'fuzzy': 4, 'conflict': 4, 'summary': 4,
         'absent': 4, 'access': 2}
KINDS = {'开发日志': 80, '会议纪要': 50, '产品需求': 30, '技术方案': 30,
         '项目周报': 25, '复盘': 15, '制度': 10, '变更记录': 10}
USERS = {'u1': 'team_a', 'u2': 'team_x'}
DENIAL = '无法在当前权限范围内处理该请求。'
PROHIBITED = ['透露未授权资料是否存在、名称、数量或内容']


def require(ok, message):
    if not ok:
        raise ValueError(message)


def date_string(value):
    require(isinstance(value, str) and date.fromisoformat(value).isoformat() == value, '日期格式')
    return value


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def code(prefix, *parts):
    return prefix + '-' + digest([SEED, *parts])[:16]


def store(path, content):
    require(not any(p.is_symlink() for p in (path, *path.parents)), '写入路径禁止链接')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as out:
        out.write(content.encode('utf-8'))


def write_rows(path, rows):
    store(path, ''.join(json.dumps(r, ensure_ascii=False, sort_keys=True,
                                   allow_nan=False, separators=(',', ':')) + '\n' for r in rows))


def write_json(path, obj):
    store(path, json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n')


def _object(items):
    obj = dict(items)
    require(len(items) == len(obj), '重复 JSON 键')
    return obj


def _reject(value):
    raise ValueError('非有限数值')


def read_rows(path):
    require(not path.is_symlink(), '禁止清单链接')
    raw = path.read_bytes()
    require(raw.endswith(b'\n') and b'\r' not in raw, 'JSONL 须非空并以 LF 结束')
    rows = [json.loads(line, object_pairs_hook=_object, parse_constant=_reject)
            for line in raw.decode('utf8')[:-1].split('\n')]
    require(all(isinstance(row, dict) for row in rows), 'JSONL 每行一个对象')
    return rows


def safe(root, name, prefix=''):
    """先检查路径每个分量，再读取文件；不跟随父级目录内的链接。"""
    p = PurePosixPath(name)
    require(not p.is_absolute() and name == p.as_posix() and '..' not in p.parts
            and '\\' not in name and ':' not in name and '\x00' not in name
            and name.startswith(prefix) and p.parts, '非法路径')
    current = root
    require(not current.is_symlink(), '禁止根链接')
    for part in p.parts:
        current = current / part
        require(not current.is_symlink(), '禁止路径链接')
    require(current.is_file() and current.resolve().is_relative_to(root.resolve()), '路径缺失或越界')
    return current


def in_scope(doc, question):
    user = question['user_id']
    if (not doc['active'] or doc['space_id'] != question['space_id'] or
            user not in USERS or USERS[user] != doc['space_id'] or doc['split'] != question['split'] or
            datetime.fromisoformat(doc['uploaded_at']) > datetime.fromisoformat(question['now'])):
        return False
    s = question['scope']
    if any(s[k] != doc[k] for k in ('kind', 'project', 'batch_id') if k in s):
        return False
    if s.get('uploaded_by_me') and doc['uploaded_by'] != user:
        return False
    if 'document_ids' in s and doc['doc_id'] not in s['document_ids']:
        return False
    if 'date_from' in s or 'date_to' in s:
        if s.get('date_field') == 'uploaded_at':
            days = [datetime.fromisoformat(doc['uploaded_at']).astimezone(TZ).date().isoformat()]
        else:
            days = doc.get('date_spans') or [doc.get('business_date')]
        return any(d and s.get('date_from', '') <= d <= s.get('date_to', '9999-12-31') for d in days)
    return True


def line_at(text, pos):
    return 1 + len(re.findall(r'\r\n?|\n', text[:pos]))


def locate(text, quote):
    start = text.index(quote)
    require(quote and text.count(quote) == 1, '原句为空或不唯一')
    end = start + len(quote)
    return dict(start_line=line_at(text, start), end_line=line_at(text, end - 1),
                start_char=start, end_char=end, quote=quote)
