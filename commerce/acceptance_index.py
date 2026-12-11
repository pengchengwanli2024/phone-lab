"""Read-only index of the 42 product requirements and their evidence boundaries.

The index joins the checked-in requirement specification with the latest local
engineering receipt and the independent collection-window result. It never
promotes engineering evidence to real-store, host, device or business
acceptance.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
from datetime import datetime, timezone

from acceptance_engineering import read_engineering_receipt
from research import canonical, digest

READ_ONLY = {
    'commerce_acceptance_index',
    'commerce_acceptance_handoff_export',
    'commerce_acceptance_handoff_preview',
}
SCHEMA = 'commerce-acceptance-index-v1'
HANDOFF_SCHEMA = 'commerce-external-acceptance-handoff-v1'
EVIDENCE_SCHEMA = 'commerce-acceptance-evidence-v1'
REQUIREMENT = re.compile(
    r'^\*\*([BAUXO]\d{2})[ \t\u3000]+(.+?)\s+·\s+(P\d)\s+·\s+(.+?)\*\*\s*$'
)
LOCAL_LINK = re.compile(r'\[([^\]]+)\]\(([^)]+)\)')
REQUIRED_IDS = {
    *(f'B{number:02}' for number in range(1, 13)),
    *(f'A{number:02}' for number in range(1, 9)),
    *(f'U{number:02}' for number in range(1, 9)),
    *(f'X{number:02}' for number in range(1, 9)),
    *(f'O{number:02}' for number in range(1, 7)),
}
GROUP_LABELS = {
    '经营业务': 'business',
    '智能体与自动化': 'automation',
    '界面与多端交互': 'interface',
    '技能、插件与协议': 'capabilities',
    '运行与交付': 'operations',
}
EXTERNAL_LANES = (
    {
        'id': 'shop',
        'label': '真实店铺与履约',
        'detail': 'Ozon 订单范围、库存可售口径、平台写入、审核、可购买回读及仓储承运仍需按目标店铺签收。',
    },
    {
        'id': 'channels',
        'label': '真实消息渠道',
        'detail': '飞书、企业微信、微信和钉钉的账号映射、发送、接收、失败/未知与人员接管仍需分别留证。',
    },
    {
        'id': 'hosts_devices',
        'label': '原生宿主与物理设备',
        'detail': 'Harness、Codex、Hermes 的实际桌面版本、物理手机、目标服务器与跨网撤权仍需实机验收。',
    },
    {
        'id': 'models',
        'label': '真实模型质量与费用',
        'detail': '真实模型的独立人工质量结论、供应商计费、目标硬件与长期服务仍需外部证据。',
    },
    {
        'id': 'rights',
        'label': '法律、隐私与素材权利',
        'detail': '素材使用权、类目与平台规则、独立隐私/法律审阅仍需负责人或专业人员签认。',
    },
    {
        'id': 'local_contract',
        'label': '本地契约与工程复核',
        'detail': '对无需外部平台/设备即可完成契约验证的本地需求，绑定受检工程回执与负责人复核签认。',
    },
)


def definitions(schema, string):
    identity = {'type': 'string', 'minLength': 1, 'maxLength': 160}
    scope_text = {'type': 'string', 'minLength': 1, 'maxLength': 200}
    limitation_text = {'type': 'string', 'minLength': 1, 'maxLength': 300}
    evidence_text = {'type': 'string', 'minLength': 1, 'maxLength': 2000}
    return [
        (
            'commerce_acceptance_index',
            '只读统一验收索引：对齐42项需求、本地工程依据、采集稳定性与仍需外部签收的边界；不执行或批准任何动作',
            schema(),
        ),
        (
            'commerce_acceptance_handoff_export',
            '只读生成42项需求的外部验收交接包模板：列出逐项验收条件和必须补充的外部凭据字段；导出不是验收、批准或执行',
            schema(),
        ),
        (
            'commerce_acceptance_evidence_record',
            '追加一条负责人提供的外部验收证据记录：绑定需求版本、对象范围、时间、来源、SHA-256、结果与确认；不执行外部动作，也不代表独立核实',
            schema(
                {
                    'requirement_id': identity,
                    'lane': {'type': 'string', 'enum': [lane['id'] for lane in EXTERNAL_LANES]},
                    'status': {'type': 'string', 'enum': ['accepted', 'rejected', 'partial']},
                    'reviewer': scope_text,
                    'observed_at': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                    'valid_until': {'type': ['string', 'null'], 'maxLength': 64},
                    'scope': {
                        'type': 'object',
                        'properties': {
                            'platform': scope_text,
                            'store_ref': scope_text,
                            'market': scope_text,
                            'object_ref': scope_text,
                            'environment': scope_text,
                        },
                        'required': ['platform', 'store_ref', 'market', 'object_ref', 'environment'],
                        'additionalProperties': False,
                    },
                    'source_ref': evidence_text,
                    'source_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64, 'pattern': '^[a-fA-F0-9]{64}$'},
                    'limitations': {'type': 'array', 'items': limitation_text, 'maxItems': 20},
                    'note': evidence_text,
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': identity,
                },
                [
                    'requirement_id', 'lane', 'status', 'reviewer', 'observed_at',
                    'scope', 'source_ref', 'source_sha256', 'limitations', 'note',
                    'confirmed', 'idempotency_key',
                ],
            ),
        ),
        (
            'commerce_acceptance_handoff_preview',
            '只读预览外部回填交接包：核对42项编号、需求版本、空白或完整记录和逐项问题；不写数据库',
            schema({'document': {'type': 'object'}}, ['document']),
        ),
        (
            'commerce_acceptance_handoff_import',
            '在预览哈希不变且明确确认后，原子追加交接包中的有效外部证据；不执行外部动作，记录仍非独立核实',
            schema(
                {
                    'document': {'type': 'object'},
                    'expected_preview_sha256': string,
                    'idempotency_key': string,
                    'confirmed': {'type': 'boolean'},
                },
                ['document', 'expected_preview_sha256', 'idempotency_key', 'confirmed'],
            ),
        ),
    ]


def _plain(value: str) -> str:
    value = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', value)
    return re.sub(r'\s+', ' ', value.replace('**', '').replace('`', '')).strip()


def _field(block: str, label: str) -> str:
    match = re.search(
        rf'^- {re.escape(label)}(?:（[^）]*）)?：(.*?)(?=^- [^\n：]+：|\Z)',
        block,
        flags=re.M | re.S,
    )
    return _plain(match.group(1)) if match else ''


def _links(block: str, root: Path, document: Path):
    rows = []
    seen = set()
    for label, target in LOCAL_LINK.findall(block):
        clean = target.split('#', 1)[0]
        if not clean or re.match(r'^[a-z]+:', clean, re.I) or clean.startswith('#'):
            continue
        resolved = (document.parent / clean).resolve()
        try:
            relative = resolved.relative_to(root.resolve()).as_posix()
        except ValueError:
            relative = clean
        identity = (label, relative)
        if identity in seen:
            continue
        seen.add(identity)
        rows.append({
            'label': _plain(label),
            'path': relative,
            'exists': resolved.is_file(),
        })
    return rows


def _parse(text: str, root: Path, document: Path):
    rows = []
    group = None
    current = None

    def finish():
        nonlocal current
        if current is None:
            return
        block = ''.join(current.pop('lines'))
        header = re.match(r'\*\*([BAUXO]\d{2})', block)
        if not header:
            current = None
            return
        links = _links(block, root, document)
        evidence = _field(block, '当前依据')
        external = _field(block, '外部边界')
        if not external:
            external = 'PRD 未单列该需求的外部边界；仍须按验收条件在目标环境分别留证。'
        acceptance_text = _field(block, '验收条件')
        entry_text = _field(block, '需求与入口')
        req_sha = digest(canonical({
            'id': current['id'],
            'title': current['title'],
            'priority': current['priority'],
            'phase': current['phase'],
            'acceptance': acceptance_text,
            'entry': entry_text,
            'external_boundary': external,
        }))
        rows.append({
            **current,
            'acceptance': acceptance_text,
            'entry': entry_text,
            'local_evidence': evidence,
            'external_boundary': external,
            'requirement_sha256': req_sha,
            'evidence_links': links,
            'local_evidence_present': bool(evidence and links),
            'external_signoff': 'not_recorded',
        })
        current = None

    for line in text.splitlines(keepends=True):
        if line.startswith('### '):
            finish()
            title = line[4:].strip()
            group = {'id': GROUP_LABELS.get(title, 'other'), 'label': title}
            continue
        matched = REQUIREMENT.match(line.rstrip('\r\n'))
        if matched:
            finish()
            ident, title, priority, phase = matched.groups()
            current = {
                'id': ident,
                'title': _plain(title),
                'priority': priority,
                'phase': _plain(phase),
                'group': group or {'id': 'other', 'label': '未分组'},
                'lines': [line],
            }
            continue
        if current is not None:
            current['lines'].append(line)
    finish()
    return rows


class AcceptanceIndex:
    def __init__(self, service, root=None):
        self.service = service
        self.core = getattr(service, 'core', None)
        self.root = Path(root or Path(__file__).resolve().parent.parent)
        self.document = self.root / 'docs/project-overview/产品需求规格说明书.md'
        if self.core is not None:
            with self.core.db() as db:
                db.execute(
                    'CREATE TABLE IF NOT EXISTS acceptance_evidence ('
                    'id TEXT PRIMARY KEY,requirement_id TEXT NOT NULL,lane TEXT NOT NULL,status TEXT NOT NULL,'
                    'reviewer TEXT NOT NULL,observed_at TEXT NOT NULL,valid_until TEXT,scope TEXT NOT NULL,'
                    'source_ref TEXT NOT NULL,source_sha256 TEXT NOT NULL,limitations TEXT NOT NULL,note TEXT NOT NULL,'
                    'document_sha256 TEXT NOT NULL,created_at TEXT NOT NULL,request_sha256 TEXT NOT NULL,'
                    'record_sha256 TEXT NOT NULL,idempotency_key TEXT NOT NULL,'
                    'UNIQUE(requirement_id,idempotency_key))'
                )
                cols = {row[1] for row in db.execute('PRAGMA table_info(acceptance_evidence)').fetchall()}
                if 'requirement_sha256' not in cols:
                    db.execute("ALTER TABLE acceptance_evidence ADD COLUMN requirement_sha256 TEXT NOT NULL DEFAULT ''")
                db.execute(
                    'CREATE TABLE IF NOT EXISTS acceptance_imports ('
                    'idempotency_key TEXT PRIMARY KEY,input_sha256 TEXT NOT NULL,'
                    'preview_sha256 TEXT NOT NULL,result TEXT NOT NULL,created_at TEXT NOT NULL)'
                )

    def invoke(self, name, args):
        if name == 'commerce_acceptance_index':
            return self.get()
        if name == 'commerce_acceptance_handoff_export':
            return self.export_handoff()
        if name == 'commerce_acceptance_evidence_record':
            return self.record(**args)
        if name == 'commerce_acceptance_handoff_preview':
            return self.preview_handoff(**args)
        if name == 'commerce_acceptance_handoff_import':
            return self.import_handoff(**args)
        raise ValueError('unknown_tool')

    def _receipt(self, document_sha256=None, evidence_paths=()):
        configured = os.environ.get('COMMERCE_ACCEPTANCE_RECEIPT')
        path = Path(configured) if configured else self.root / '.local/agent-team/builder/latest.json'
        return read_engineering_receipt(self.root, path, bool(configured), document_sha256, evidence_paths)

    def _stability(self):
        try:
            value = self.service.collections.endurance_status()
            status = 'passed' if value.get('formal_acceptance') is True else value.get('status') or 'unknown'
            return {
                'status': status,
                'elapsed_seconds': value.get('elapsed_seconds'),
                'samples': value.get('samples'),
                'max_gap_seconds': value.get('max_gap_seconds'),
                'observation_errors': value.get('observation_errors'),
                'formal_acceptance': value.get('formal_acceptance') is True,
            }
        except (AttributeError, OSError, TypeError, ValueError, KeyError):
            return {'status': 'unknown', 'formal_acceptance': False}

    def _evidence_rows(self):
        if self.core is None:
            return []
        with self.core.db() as db:
            rows = db.execute(
                'SELECT id,requirement_id,lane,status,reviewer,observed_at,valid_until,scope,'
                'source_ref,source_sha256,limitations,note,document_sha256,created_at,'
                'request_sha256,record_sha256,idempotency_key,requirement_sha256 '
                'FROM acceptance_evidence ORDER BY observed_at DESC,created_at DESC,id DESC'
            ).fetchall()
        return [
            {
                'id': row[0],
                'requirement_id': row[1],
                'lane': row[2],
                'status': row[3],
                'reviewer': row[4],
                'observed_at': row[5],
                'valid_until': row[6],
                'scope': json.loads(row[7]),
                'source_ref': row[8],
                'source_sha256': row[9],
                'limitations': json.loads(row[10]),
                'note': row[11],
                'document_sha256': row[12],
                'created_at': row[13],
                'request_sha256': row[14],
                'record_sha256': row[15],
                'idempotency_key': row[16],
                'requirement_sha256': row[17] or '',
            }
            for row in rows
        ]

    @staticmethod
    def _assessment(record, document_sha256, at=None, requirement_sha256=None):
        if record is None:
            return 'not_recorded'
        recorded_req_sha = record.get('requirement_sha256') or ''
        if recorded_req_sha and requirement_sha256:
            if recorded_req_sha != requirement_sha256:
                return 'stale_requirement_version'
        elif record['document_sha256'] != document_sha256:
            return 'stale_requirement_version'
        at = datetime.fromtimestamp(time.time() if at is None else at, timezone.utc)
        if record.get('valid_until'):
            if datetime.fromisoformat(record['valid_until'].replace('Z', '+00:00')) <= at:
                return 'expired'
        return 'recorded_' + record['status']

    def _ozon_scope(self):
        live = getattr(self.service, 'live', None)
        try:
            return live.acceptance_scope() if live is not None else None
        except (OSError, ValueError):
            return None

    def _current_assessment(self, record, document_sha256, ozon_scope, requirement_sha256=None):
        status = self._assessment(record, document_sha256, requirement_sha256=requirement_sha256)
        if status != 'recorded_accepted' or record['requirement_id'] != 'B02':
            return status
        if (
            record['lane'] != 'shop'
            or not ozon_scope
            or not ozon_scope['ready']
            or any(record['scope'].get(key) != value for key, value in ozon_scope['scope'].items())
        ):
            return 'stale_live_scope'
        return status

    @staticmethod
    def _iso(value, name, optional=False):
        if optional and value in (None, ''):
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError('acceptance_evidence_invalid_' + name)
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            raise ValueError('acceptance_evidence_invalid_' + name) from None
        if parsed.tzinfo is None:
            raise ValueError('acceptance_evidence_timezone_required')
        return parsed.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _safe_text(value, name, maximum):
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise ValueError('acceptance_evidence_invalid_' + name)
        if any(ord(char) < 32 and char not in '\n\t' for char in value):
            raise ValueError('acceptance_evidence_invalid_' + name)
        return value.strip()

    def _normalize_evidence(
        self,
        requirement_id,
        lane,
        status,
        reviewer,
        observed_at,
        valid_until,
        scope,
        source_ref,
        source_sha256,
        limitations,
        note,
        confirmed,
    ):
        if not self.document.is_file() or self.document.is_symlink():
            raise ValueError('acceptance_index_requirements_missing')
        raw = self.document.read_bytes()
        document_sha256 = hashlib.sha256(raw).hexdigest()
        requirements = _parse(raw.decode('utf-8'), self.root, self.document)
        by_id = {row['id']: row for row in requirements}
        if requirement_id not in by_id:
            raise ValueError('acceptance_evidence_unknown_requirement')
        requirement_sha256 = by_id[requirement_id]['requirement_sha256']
        lanes = {item['id'] for item in EXTERNAL_LANES}
        if lane not in lanes:
            raise ValueError('acceptance_evidence_invalid_lane')
        if status not in ('accepted', 'rejected', 'partial'):
            raise ValueError('acceptance_evidence_invalid_status')
        reviewer = self._safe_text(reviewer, 'reviewer', 200)
        observed = self._iso(observed_at, 'observed_at')
        valid = self._iso(valid_until, 'valid_until', optional=True)
        if valid and datetime.fromisoformat(valid) <= datetime.fromisoformat(observed):
            raise ValueError('acceptance_evidence_invalid_validity')
        expected_scope = {'platform', 'store_ref', 'market', 'object_ref', 'environment'}
        if not isinstance(scope, dict) or set(scope) != expected_scope:
            raise ValueError('acceptance_evidence_invalid_scope')
        clean_scope = {}
        for key in expected_scope:
            value = scope[key]
            if not isinstance(value, str) or len(value) > 200:
                raise ValueError('acceptance_evidence_invalid_scope')
            clean_scope[key] = value.strip()
        if lane in ('shop', 'channels') and not all(clean_scope[key] for key in ('platform', 'store_ref', 'market')):
            raise ValueError('acceptance_evidence_scope_required')
        if lane in ('hosts_devices', 'models', 'rights', 'local_contract') and not all(clean_scope[key] for key in ('environment', 'object_ref')):
            raise ValueError('acceptance_evidence_scope_required')
        source_ref = self._safe_text(source_ref, 'source_ref', 2000)
        if any(token in source_ref.lower() for token in ('bearer ', 'api_key=', 'password=', 'private key')):
            raise ValueError('acceptance_evidence_source_ref_contains_secret')
        if not isinstance(source_sha256, str) or not re.fullmatch(r'[a-fA-F0-9]{64}', source_sha256):
            raise ValueError('acceptance_evidence_invalid_source_sha256')
        if not isinstance(limitations, list) or len(limitations) > 20:
            raise ValueError('acceptance_evidence_invalid_limitations')
        clean_limitations = [self._safe_text(item, 'limitation', 300) for item in limitations]
        note = self._safe_text(note, 'note', 2000)
        if confirmed is not True:
            raise ValueError('acceptance_evidence_confirmation_required')
        return {
            'requirement_id': requirement_id,
            'lane': lane,
            'status': status,
            'reviewer': reviewer,
            'observed_at': observed,
            'valid_until': valid,
            'scope': clean_scope,
            'source_ref': source_ref,
            'source_sha256': source_sha256.lower(),
            'limitations': clean_limitations,
            'note': note,
            'document_sha256': document_sha256,
            'requirement_sha256': requirement_sha256,
        }

    def record(
        self,
        requirement_id,
        lane,
        status,
        reviewer,
        observed_at,
        valid_until,
        scope,
        source_ref,
        source_sha256,
        limitations,
        note,
        confirmed,
        idempotency_key,
    ):
        if self.core is None:
            raise ValueError('acceptance_evidence_store_unavailable')
        request = self._normalize_evidence(
            requirement_id,
            lane,
            status,
            reviewer,
            observed_at,
            valid_until,
            scope,
            source_ref,
            source_sha256,
            limitations,
            note,
            confirmed,
        )
        key = self._safe_text(idempotency_key, 'idempotency_key', 160)
        document_sha256 = request['document_sha256']
        requirement_sha256 = request['requirement_sha256']
        request_sha256 = digest(canonical(request))
        with self.core.atomic(reuse=True) as db:
            prior = db.execute(
                'SELECT id,requirement_id,lane,status,reviewer,observed_at,valid_until,scope,'
                'source_ref,source_sha256,limitations,note,document_sha256,created_at,'
                'request_sha256,record_sha256,idempotency_key,requirement_sha256 '
                'FROM acceptance_evidence WHERE requirement_id=? AND idempotency_key=?',
                (requirement_id, key),
            ).fetchone()
            if prior:
                if prior[14] != request_sha256:
                    raise ValueError('acceptance_evidence_idempotency_conflict')
                return self._record_response(prior, document_sha256, requirement_sha256)
            created_at = datetime.now(timezone.utc).isoformat()
            record_id = 'ace_' + digest(canonical([requirement_id, key, created_at, request_sha256]))[:32]
            record_payload = {**request, 'id': record_id, 'created_at': created_at}
            record_sha256 = digest(canonical(record_payload))
            db.execute(
                'INSERT INTO acceptance_evidence VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (
                    record_id,
                    request['requirement_id'],
                    request['lane'],
                    request['status'],
                    request['reviewer'],
                    request['observed_at'],
                    request['valid_until'],
                    canonical(request['scope']),
                    request['source_ref'],
                    request['source_sha256'],
                    canonical(request['limitations']),
                    request['note'],
                    document_sha256,
                    created_at,
                    request_sha256,
                    record_sha256,
                    key,
                    requirement_sha256,
                ),
            )
            row = db.execute(
                'SELECT id,requirement_id,lane,status,reviewer,observed_at,valid_until,scope,'
                'source_ref,source_sha256,limitations,note,document_sha256,created_at,'
                'request_sha256,record_sha256,idempotency_key,requirement_sha256 '
                'FROM acceptance_evidence WHERE id=?',
                (record_id,),
            ).fetchone()
        return self._record_response(row, document_sha256, requirement_sha256)

    @staticmethod
    def _blank_return_record(value):
        if not isinstance(value, dict):
            return False
        scope = value.get('scope') if isinstance(value.get('scope'), dict) else {}
        return (
            value.get('lane') in (None, '')
            and value.get('result') in (None, '')
            and value.get('reviewer') in (None, '')
            and value.get('observed_at') in (None, '')
            and value.get('valid_until') in (None, '')
            and not any(scope.get(key) for key in ('platform', 'store_ref', 'market', 'object_ref', 'environment'))
            and value.get('source_ref') in (None, '')
            and value.get('source_sha256') in (None, '')
            and value.get('notes') in (None, '')
            and not value.get('limitations')
            and value.get('confirmed') in (False, None)
        )

    def _preview_handoff(self, document):
        if not isinstance(document, dict) or document.get('schema') != HANDOFF_SCHEMA:
            raise ValueError('acceptance_handoff_schema_invalid')
        rows = document.get('requirements')
        if not isinstance(rows, list) or len(rows) != 42:
            raise ValueError('acceptance_handoff_requirements_invalid')
        identifiers = [row.get('id') if isinstance(row, dict) else None for row in rows]
        if len(set(identifiers)) != 42 or set(identifiers) != REQUIRED_IDS:
            raise ValueError('acceptance_handoff_requirement_set_mismatch')
        raw = self.document.read_bytes()
        current_document_sha256 = hashlib.sha256(raw).hexdigest()
        generated = document.get('generated_from') if isinstance(document.get('generated_from'), dict) else {}
        current_source = generated.get('requirements_document_sha256') == current_document_sha256
        prepared = []
        records = []
        issues = []
        if not current_source:
            issues.append({'requirement_id': None, 'code': 'acceptance_handoff_requirement_version_mismatch'})
        for row in rows:
            requirement_id = row['id']
            returned = row.get('return_record')
            if not isinstance(returned, dict):
                issues.append({'requirement_id': requirement_id, 'code': 'acceptance_handoff_return_record_missing'})
                records.append({'requirement_id': requirement_id, 'state': 'invalid', 'error': 'acceptance_handoff_return_record_missing'})
                continue
            if self._blank_return_record(returned):
                records.append({'requirement_id': requirement_id, 'state': 'blank', 'error': None})
                continue
            try:
                normalized = self._normalize_evidence(
                    requirement_id=requirement_id,
                    lane=returned.get('lane'),
                    status=returned.get('result'),
                    reviewer=returned.get('reviewer'),
                    observed_at=returned.get('observed_at'),
                    valid_until=returned.get('valid_until'),
                    scope=returned.get('scope'),
                    source_ref=returned.get('source_ref'),
                    source_sha256=returned.get('source_sha256'),
                    limitations=returned.get('limitations'),
                    note=returned.get('notes'),
                    confirmed=returned.get('confirmed'),
                )
            except (TypeError, ValueError) as error:
                code = str(error) if isinstance(error, ValueError) else 'acceptance_handoff_record_invalid'
                issues.append({'requirement_id': requirement_id, 'code': code})
                records.append({'requirement_id': requirement_id, 'state': 'invalid', 'error': code})
                continue
            prepared.append(normalized)
            records.append({
                'requirement_id': requirement_id,
                'state': 'ready',
                'error': None,
                'status': normalized['status'],
                'lane': normalized['lane'],
                'reviewer': normalized['reviewer'],
                'observed_at': normalized['observed_at'],
            })
        completed = len(prepared)
        ready = current_source and not issues and completed > 0
        body = {
            'schema': 'commerce-acceptance-handoff-preview-v1',
            'read_only': True,
            'external_execution_allowed': False,
            'current_requirement_version': current_source,
            'requirements_document_sha256': current_document_sha256,
            'input_sha256': digest(canonical(document)),
            'summary': {
                'requirements_total': 42,
                'blank_records': sum(record['state'] == 'blank' for record in records),
                'ready_records': completed,
                'invalid_records': sum(record['state'] == 'invalid' for record in records),
                'issue_count': len(issues),
            },
            'can_import': ready,
            'blocked_reason': (
                None if ready
                else 'acceptance_handoff_requirement_version_mismatch' if not current_source
                else 'acceptance_handoff_records_invalid' if issues
                else 'acceptance_handoff_no_records'
            ),
            'issues': issues,
            'records': records,
        }
        body['preview_sha256'] = digest(canonical(body))
        return body, prepared

    def preview_handoff(self, document):
        preview, _ = self._preview_handoff(document)
        return preview

    def import_handoff(self, document, expected_preview_sha256, idempotency_key, confirmed):
        if self.core is None:
            raise ValueError('acceptance_evidence_store_unavailable')
        if confirmed is not True:
            raise ValueError('acceptance_handoff_confirmation_required')
        if not isinstance(expected_preview_sha256, str) or not re.fullmatch(r'[a-f0-9]{64}', expected_preview_sha256):
            raise ValueError('acceptance_handoff_preview_changed')
        preview, prepared = self._preview_handoff(document)
        if preview['preview_sha256'] != expected_preview_sha256:
            raise ValueError('acceptance_handoff_preview_changed')
        if not preview['can_import']:
            raise ValueError(preview['blocked_reason'] or 'acceptance_handoff_not_ready')
        key = self._safe_text(idempotency_key, 'idempotency_key', 160)
        input_sha256 = preview['input_sha256']
        with self.core.atomic(reuse=True) as db:
            prior = db.execute(
                'SELECT input_sha256,preview_sha256,result FROM acceptance_imports WHERE idempotency_key=?',
                (key,),
            ).fetchone()
            if prior:
                if prior[0] != input_sha256 or prior[1] != expected_preview_sha256:
                    raise ValueError('acceptance_handoff_idempotency_conflict')
                result = json.loads(prior[2])
                return {**result, 'replayed': True}
            imported = []
            for record in prepared:
                item_key = 'handoff:' + digest(canonical([key, record['requirement_id']]))[:40]
                fields = {key: value for key, value in record.items() if key not in ('document_sha256', 'requirement_sha256')}
                imported.append(self.record(
                    **fields,
                    confirmed=True,
                    idempotency_key=item_key,
                ))
            result = {
                'schema': 'commerce-acceptance-handoff-import-v1',
                'external_execution_allowed': False,
                'independently_verified': False,
                'preview_sha256': preview['preview_sha256'],
                'input_sha256': input_sha256,
                'imported_count': len(imported),
                'imported_record_ids': [item['record']['id'] for item in imported],
                'requirements': [item['record']['requirement_id'] for item in imported],
                'replayed': False,
            }
            db.execute(
                'INSERT INTO acceptance_imports VALUES (?,?,?,?,?)',
                (key, input_sha256, preview['preview_sha256'], canonical(result), datetime.now(timezone.utc).isoformat()),
            )
        return result

    def _record_response(self, row, document_sha256, requirement_sha256=None):
        record = {
            'id': row[0],
            'requirement_id': row[1],
            'lane': row[2],
            'status': row[3],
            'reviewer': row[4],
            'observed_at': row[5],
            'valid_until': row[6],
            'scope': json.loads(row[7]),
            'source_ref': row[8],
            'source_sha256': row[9],
            'limitations': json.loads(row[10]),
            'note': row[11],
            'document_sha256': row[12],
            'created_at': row[13],
            'request_sha256': row[14],
            'record_sha256': row[15],
            'idempotency_key': row[16],
            'requirement_sha256': row[17] if len(row) > 17 and row[17] else '',
        }
        ozon_scope = self._ozon_scope() if record['requirement_id'] == 'B02' else None
        assessment = self._current_assessment(record, document_sha256, ozon_scope, requirement_sha256=requirement_sha256)
        return {
            'schema': EVIDENCE_SCHEMA,
            'external_execution_allowed': False,
            'independently_verified': False,
            'record': record,
            'record_sha256': record['record_sha256'],
            'external_signoff': assessment,
            'counts_for_external_signoff': assessment == 'recorded_accepted',
        }

    def get(self):
        if not self.document.is_file() or self.document.is_symlink():
            raise ValueError('acceptance_index_requirements_missing')
        raw = self.document.read_bytes()
        document_sha256 = hashlib.sha256(raw).hexdigest()
        requirements = _parse(raw.decode('utf-8'), self.root, self.document)
        identifiers = [row['id'] for row in requirements]
        if len(identifiers) != 42 or set(identifiers) != REQUIRED_IDS or len(set(identifiers)) != 42:
            raise ValueError('acceptance_index_requirements_invalid')
        groups = []
        for row in requirements:
            if row['group'] not in groups:
                groups.append(row['group'])
        group_counts = {
            group['id']: sum(row['group']['id'] == group['id'] for row in requirements)
            for group in groups
        }
        linked = sum(row['local_evidence_present'] for row in requirements)
        broken = sum(
            not link['exists']
            for row in requirements
            for link in row['evidence_links']
        )
        evidence = self._evidence_rows()
        ozon_scope = self._ozon_scope()
        by_requirement = {}
        for record in evidence:
            by_requirement.setdefault(record['requirement_id'], []).append(record)
        for row in requirements:
            records = by_requirement.get(row['id'], [])
            current = records[0] if records else None
            row['external_signoff'] = self._current_assessment(
                current, document_sha256, ozon_scope, requirement_sha256=row['requirement_sha256']
            )
            if row['id'] == 'B02':
                row['ozon_scope'] = ozon_scope
            row['current_external_record'] = current
            row['external_records'] = records
        accepted = sum(row['external_signoff'] == 'recorded_accepted' for row in requirements)
        with_records = sum(bool(row['external_records']) for row in requirements)
        accepted_by_lane = {
            lane['id']: sum(
                row['external_signoff'] == 'recorded_accepted'
                and row['current_external_record']['lane'] == lane['id']
                for row in requirements
            )
            for lane in EXTERNAL_LANES
        }
        links = [link for row in requirements for link in row['evidence_links']]
        receipt = self._receipt(document_sha256, {link['path'] for link in links})
        changed_links = set(receipt.get('source_binding', {}).get('changed_evidence_paths', ()))
        for link in links:
            if link['path'] in changed_links:
                link['changed_since_receipt'] = True
        return {
            'schema': SCHEMA,
            'read_only': True,
            'actions_enabled': False,
            'external_execution_allowed': False,
            'checked_at': time.time(),
            'source': {
                'document': 'docs/project-overview/产品需求规格说明书.md',
                'document_sha256': document_sha256,
                'requirements_total': len(requirements),
                'groups': groups,
                'group_counts': group_counts,
                'local_evidence_linked': linked,
                'broken_evidence_links': broken,
            },
            'summary': {
                'requirements_total': len(requirements),
                'local_evidence_linked': linked,
                'external_signoff_recorded': accepted,
                'external_signoff_pending': len(requirements) - accepted,
                'external_requirements_with_records': with_records,
                'external_records_total': len(evidence),
            },
            'engineering': receipt,
            'stability': self._stability(),
            'external_lanes': [
                {
                    **lane,
                    'status': 'evidence_recorded' if accepted_by_lane[lane['id']] else 'needs_external_evidence',
                    'accepted_requirements': accepted_by_lane[lane['id']],
                }
                for lane in EXTERNAL_LANES
            ],
            'requirements': requirements,
        }

    def export_handoff(self):
        """Generate a blank external-evidence request; never record acceptance."""
        index = self.get()
        record_template = {
            'lane': '',
            'result': None,
            'reviewer': '',
            'observed_at': '',
            'valid_until': '',
            'scope': {
                'platform': '',
                'store_ref': '',
                'market': '',
                'object_ref': '',
                'environment': '',
            },
            'source_ref': '',
            'source_sha256': '',
            'notes': '',
            'limitations': [],
            'confirmed': False,
        }
        body = {
            'schema': HANDOFF_SCHEMA,
            'generated_at': index['checked_at'],
            'scope': 'all_42_product_requirements',
            'handoff_status': (
                'awaiting_external_evidence'
                if index['summary']['external_signoff_pending']
                else 'all_requirements_recorded'
            ),
            'export_is_evidence': False,
            'external_execution_allowed': False,
            'actions_enabled': False,
            'generated_from': {
                'requirements_document_sha256': index['source']['document_sha256'],
                'engineering_run_id': index['engineering'].get('run_id'),
                'engineering_receipt_sha256': index['engineering'].get('sha256'),
                'engineering_status': index['engineering']['status'],
                'engineering_recorded_status': index['engineering'].get('recorded_status'),
                'engineering_profile': index['engineering'].get('profile'),
                'engineering_source_binding': index['engineering'].get('source_binding'),
                'stability_status': index['stability']['status'],
            },
            'summary': {
                'requirements_total': index['summary']['requirements_total'],
                'local_evidence_linked': index['summary']['local_evidence_linked'],
                'external_signoff_recorded': index['summary']['external_signoff_recorded'],
                'external_signoff_pending': index['summary']['external_signoff_pending'],
            },
            'record_contract': {
                'required_fields': [
                    'lane',
                    'result',
                    'reviewer',
                    'observed_at',
                    'scope',
                    'source_ref',
                    'source_sha256',
                    'notes',
                    'confirmed',
                ],
                'accepted_results': ['accepted', 'rejected', 'partial'],
                'acceptance_rule': (
                    'Only the exact external object and current evidence version may support an accepted record. '
                    'A blank template, local test pass, queue entry, task identifier or exported handoff is not acceptance.'
                ),
                'ozon_b02_scope': (
                    'Copy platform, store_ref, market and object_ref from acceptance_scope.scope in '
                    'the same Ozon scope review package. Both snapshots must remain fresh and individually confirmed.'
                ),
            },
            'external_lanes': index['external_lanes'],
            'requirements': [
                {
                    'id': row['id'],
                    'title': row['title'],
                    'priority': row['priority'],
                    'phase': row['phase'],
                    'group': row['group'],
                    'acceptance': row['acceptance'],
                    'required_external_evidence': row['external_boundary'],
                    'local_implementation_refs': [
                        {'label': link['label'], 'path': link['path']}
                        for link in row['evidence_links']
                        if link['exists']
                    ],
                    'external_signoff': row['external_signoff'],
                    'return_record': dict(record_template),
                }
                for row in index['requirements']
            ],
        }
        encoded = json.dumps(
            body,
            ensure_ascii=False,
            sort_keys=True,
            separators=(',', ':'),
        ).encode('utf-8')
        body['package_sha256'] = hashlib.sha256(encoded).hexdigest()
        return body
