"""Read-only public-source scan with path/category findings and no matched values."""
from pathlib import Path
import re

SCHEMA = 'commerce-public-source-privacy-v1'
TEXT = {'.py', '.sh', '.md', '.txt', '.json', '.toml', '.yaml', '.yml', '.js', '.mjs', '.ts', '.tsx', '.css', '.html'}
SKIP = {'node_modules', '__pycache__', '.local', '.commerce-state', '.harness2', '.git', '.build', 'shots', 'venv', '.venv', 'dist', 'build', 'qa', 'tests'}
PUBLIC_ROOTS = ('commerce', 'ios', 'android', 'network', 'docs', 'scripts', 'monitor', 'design', 'crawlers')
PUBLIC_PATTERNS = {
    'local_home_path': re.compile(r'/Users/[A-Za-z0-9._-]+/'),
    'email': re.compile(r'(?<![\w<])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![\w>])'),
    'user_bundle': re.compile(r'com\.(?:pengchengkeji|zhangzixuan0808)\b', re.I),
}
IOS_PATTERNS = {
    'device_udid': re.compile(r'\b(?:[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}|[0-9]{8}[0-9A-Fa-f]{16,})\b'),
    'profile_uuid': re.compile(r'\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b'),
    'team_literal': re.compile(r'(?:DEVELOPMENT_TEAM|IOS_TEAM_ID)[=: ]+[A-Z0-9]{10}\b'),
    'apple_identity': re.compile(r'Apple Development:[^\n<]*@'),
}


def public_text_files(root):
    root = Path(root)
    candidates = [path for name in PUBLIC_ROOTS for path in (root / name).rglob('*') if (root / name).is_dir()]
    candidates.extend(path for path in root.iterdir() if path.is_file())
    for path in candidates:
        if not path.is_file() or path.suffix.lower() not in TEXT:
            continue
        relative = path.relative_to(root)
        if any(part in SKIP or (part.startswith('.') and part != '.github') for part in relative.parts):
            continue
        if path.stat().st_size <= 2_000_000:
            yield relative, path


def scan_public_sources(root):
    root = Path(root)
    findings = []
    checked = 0
    for relative, path in public_text_files(root):
        checked += 1
        text = path.read_text(errors='replace')
        patterns = dict(PUBLIC_PATTERNS)
        if relative.parts and relative.parts[0] == 'ios':
            patterns.update(IOS_PATTERNS)
        categories = sorted(name for name, pattern in patterns.items() if pattern.search(text))
        if categories:
            findings.append({'path': relative.as_posix(), 'categories': categories})
    return {
        'schema': SCHEMA,
        'status': 'review_required' if findings else 'passed',
        'files_checked': checked,
        'findings': findings,
        'independently_reviewed': False,
        'limitations': [
            '文本规则扫描，不检查二进制附件、图片元数据或历史提交。',
            'QA/测试目录可包含专门构造的脱敏样本，未纳入该扫描。',
            '通过不代表法律、隐私或公开发布审批。',
        ],
    }
