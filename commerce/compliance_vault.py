"""Durable SKU x Market compliance certificate vault and pre-listing gate engine.

Maintains a fail-closed, auditable certificate ledger per ``(sku, market_id, cert_type)``
covering multi-region regulatory gates (10-digit US HTS / HS codes, EU GPSR EU
Responsible Person & safety dossiers, EPR packaging/WEEE/battery registrations,
Saudi SABER/SASO, UAE ESMA, Mexican RFC/IOR, Russian Chestny ZNAK / EAC,
CE/UKCA, FCC, UL/UN38.3, FDA, CPSC/CPC, VAT/tax IDs).

Invariants:
- Derives required market/category/fulfillment certificates dynamically from
  ``commerce/market_profiles.py`` (zero duplicated policy rules).
- Fail-closed evaluation: missing, expired, revoked, or not-yet-effective
  certificates NEVER pass compliance gates; never fabricates expiry dates or
  assumes exemptions.
- Every write runs inside ``Core.atomic()`` with strict ``confirmed is True``,
  optimistic concurrency (``expected_record_sha256`` required on updates and
  revocations), and strict ``idempotency_key`` replay/conflict protection.
- Rejects credential/secret keys in metadata; zero external network calls;
  ``external_execution_allowed`` is always ``False``.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
import hmac
import json
import re
import threading
from typing import Any, Mapping

from business_workflows.store import digest, encoded
import market_profiles

SCHEMA_LIST = 'commerce-compliance-vault-list-v1'
SCHEMA_UPSERT = 'commerce-compliance-vault-upsert-v1'
SCHEMA_GATE = 'commerce-compliance-gate-v1'
SCHEMA_EXPIRING = 'commerce-compliance-vault-expiring-v1'

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_CERT_TYPE_RE = re.compile(r'^[A-Z0-9][A-Z0-9_.-]{0,63}$')
_META_KEY_RE = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
_HS_CHARS_RE = re.compile(r'^[0-9][0-9.\s-]{4,19}[0-9]$')
_FORBIDDEN_META_TOKENS = (
    'secret',
    'password',
    'passwd',
    'token',
    'api_key',
    'apikey',
    'private_key',
    'authorization',
    'cookie',
    'credential',
)

MAX_METADATA_KEYS = 20
MAX_METADATA_BYTES = 4096

CERT_CATALOG: tuple[dict[str, Any], ...] = (
    {
        'code': 'HTS_10',
        'label': '10-digit US HTS / customs tariff classification',
        'region': 'NA',
        'aliases': (),
        'expiry_recommended': False,
    },
    {
        'code': 'HS_CODE',
        'label': 'HS / TN VED customs tariff code (6-10 digits)',
        'region': 'GLOBAL',
        'aliases': (),
        'expiry_recommended': False,
    },
    {
        'code': 'RU_LABELING',
        'label': 'Russian packaging & safety labeling dossier',
        'region': 'RU',
        'aliases': (),
        'expiry_recommended': False,
    },
    {
        'code': 'EAC',
        'label': 'EAEU EAC conformity certificate / declaration',
        'region': 'RU',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'CHESTNY_ZNAK',
        'label': 'RU Chestny ZNAK (CRPT Data Matrix) registration',
        'region': 'RU',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'EU_VAT',
        'label': 'EU / UK VAT or IOSS tax registration',
        'region': 'EU',
        'aliases': ('UK_VAT', 'IOSS'),
        'expiry_recommended': False,
    },
    {
        'code': 'GPSR_EU_RP',
        'label': 'EU GPSR Responsible Person & safety documentation',
        'region': 'EU',
        'aliases': ('GPSR',),
        'expiry_recommended': True,
    },
    {
        'code': 'EPR_PACKAGING',
        'label': 'EU EPR packaging registration (e.g. DE LUCID / FR CITEO)',
        'region': 'EU',
        'aliases': ('EPR_LUCID', 'LUCID'),
        'expiry_recommended': True,
    },
    {
        'code': 'EPR_WEEE',
        'label': 'EU WEEE electronics EPR registration',
        'region': 'EU',
        'aliases': ('WEEE',),
        'expiry_recommended': True,
    },
    {
        'code': 'EPR_BATTERY',
        'label': 'EU Battery Regulation EPR registration',
        'region': 'EU',
        'aliases': ('BATTERY_EPR',),
        'expiry_recommended': True,
    },
    {
        'code': 'CE_UKCA',
        'label': 'CE (EU) / UKCA (UK) conformity declaration',
        'region': 'EU',
        'aliases': ('CE', 'UKCA'),
        'expiry_recommended': True,
    },
    {
        'code': 'EU_CPNP',
        'label': 'EU CPNP / UK SCPN cosmetic safety notification',
        'region': 'EU',
        'aliases': ('UK_SCPN',),
        'expiry_recommended': True,
    },
    {
        'code': 'FCC',
        'label': 'FCC SDoC / FCC ID radio & EMC authorization',
        'region': 'NA',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'UL_UN38_3',
        'label': 'UL safety test report + UN38.3 lithium battery transport dossier',
        'region': 'NA',
        'aliases': ('UL', 'UN38_3'),
        'expiry_recommended': True,
    },
    {
        'code': 'FDA',
        'label': 'FDA facility / product registration (MoCRA / FSVP / 510k)',
        'region': 'NA',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'CPSC_CPC',
        'label': 'CPSC Children Product Certificate (CPC) + lab report',
        'region': 'NA',
        'aliases': ('CPSC', 'CPC'),
        'expiry_recommended': True,
    },
    {
        'code': 'SABER_SASO',
        'label': 'Saudi SABER / SASO PCoC / SCoC conformity certificate',
        'region': 'ME',
        'aliases': ('SABER', 'SASO'),
        'expiry_recommended': True,
    },
    {
        'code': 'ESMA',
        'label': 'UAE ESMA / ECAS product conformity certificate',
        'region': 'ME',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'SFDA',
        'label': 'Saudi SFDA health / cosmetics / food clearance',
        'region': 'ME',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'KSA_VAT',
        'label': 'Saudi ZATCA VAT (15%) / UAE VAT (5%) registration',
        'region': 'ME',
        'aliases': ('ZATCA_VAT', 'UAE_VAT'),
        'expiry_recommended': False,
    },
    {
        'code': 'MX_RFC',
        'label': 'Mexican RFC tax ID & Padron de Importadores (IOR)',
        'region': 'LATAM',
        'aliases': ('RFC',),
        'expiry_recommended': False,
    },
    {
        'code': 'MX_CBT_T1_DECLARED',
        'label': 'Mexico CBT Clave T1 33.5% simplified tariff declaration',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': False,
    },
    {
        'code': 'NOM_CERT',
        'label': 'Mexican NOM safety / labeling certification',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'COFEPRIS',
        'label': 'Mexico COFEPRIS health / sanitary registration',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'BR_CNPJ',
        'label': 'Brazilian CNPJ local entity & RADAR import registration',
        'region': 'LATAM',
        'aliases': ('CNPJ',),
        'expiry_recommended': False,
    },
    {
        'code': 'BR_REMESSA_CONFORME',
        'label': 'Brazil Remessa Conforme CBT enrollment / buyer CPF readiness',
        'region': 'LATAM',
        'aliases': ('REMESSA_CONFORME', 'BR_CPF', 'CPF'),
        'expiry_recommended': False,
    },
    {
        'code': 'ANATEL',
        'label': 'Brazil ANATEL telecom / RF homologation',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'INMETRO',
        'label': 'Brazil INMETRO conformity certification',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'ANVISA',
        'label': 'Brazil ANVISA sanitary registration',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'CL_RUT',
        'label': 'Chile RUT tax registration',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': False,
    },
    {
        'code': 'CL_CBT_CUSTOMS',
        'label': 'Chile CBT customs & 19% IVA readiness',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': False,
    },
    {
        'code': 'SEC_CL',
        'label': 'Chile SEC electrical safety certification',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'ISP_CL',
        'label': 'Chile ISP sanitary registration',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'CO_RUT_NIT',
        'label': 'Colombia RUT / NIT tax registration',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': False,
    },
    {
        'code': 'CO_CBT_DIAN',
        'label': 'Colombia CBT DIAN customs readiness',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': False,
    },
    {
        'code': 'RETIE',
        'label': 'Colombia RETIE electrical safety certification',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'CRC_CO',
        'label': 'Colombia CRC telecom homologation',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
    {
        'code': 'INVIMA',
        'label': 'Colombia INVIMA sanitary registration',
        'region': 'LATAM',
        'aliases': (),
        'expiry_recommended': True,
    },
)

_CERT_LABEL_MAP: dict[str, str] = {}
for _entry in CERT_CATALOG:
    _CERT_LABEL_MAP[_entry['code']] = _entry['label']
    for _alias in _entry['aliases']:
        _CERT_LABEL_MAP[_alias] = _entry['label']

READ_ONLY = frozenset({
    'commerce_compliance_vault_get',
    'commerce_compliance_gate_evaluate',
    'commerce_compliance_vault_expiring',
})

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_compliance_vault_get',
        'description': (
            '只读查询 SKU × 市场合规证照台账（HTS/HS、EU GPSR/EPR、SABER/ESMA、MX RFC、'
            'RU 诚实标签、CE/FCC/UL/FDA/CPSC 等），返回有效/即将到期/已过期/已吊销状态与汇总。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'market_id': {'type': 'string', 'enum': list(market_profiles.MARKET_IDS)},
                'cert_type': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'include_revoked': {'type': 'boolean'},
                'within_days': {'type': 'integer', 'minimum': 0, 'maximum': 365},
                'as_of_date': {'type': 'string', 'minLength': 10, 'maxLength': 10},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 500},
            },
            'required': [],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': True,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
    {
        'name': 'commerce_compliance_vault_upsert',
        'description': (
            '按显式确认与幂等键原子写入、更新或吊销 SKU × 市场合规证照记录（含证据 SHA-256、'
            '发证机构、签发/到期日与版本哈希防并发覆盖）；仅写本机账本，不发起外部调用。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'market_id': {'type': 'string', 'enum': list(market_profiles.MARKET_IDS)},
                'cert_type': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'certificate_ref': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'evidence_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64},
                'issuer': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'issued_at': {'type': 'string', 'minLength': 10, 'maxLength': 10},
                'expires_at': {'type': 'string', 'minLength': 10, 'maxLength': 10},
                'revoked': {'type': 'boolean'},
                'revocation_reason': {'type': 'string', 'minLength': 1, 'maxLength': 300},
                'metadata': {'type': 'object'},
                'expected_record_sha256': {'type': 'string', 'minLength': 64, 'maxLength': 64},
                'confirmed': {'type': 'boolean'},
                'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'actor': {'type': 'string', 'minLength': 1, 'maxLength': 80},
                'as_of_date': {'type': 'string', 'minLength': 10, 'maxLength': 10},
            },
            'required': [
                'sku',
                'market_id',
                'cert_type',
                'certificate_ref',
                'evidence_sha256',
                'issuer',
                'issued_at',
                'confirmed',
                'idempotency_key',
            ],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': False,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
    {
        'name': 'commerce_compliance_gate_evaluate',
        'description': (
            '只读基于 market_profiles 规则与本机合规证照台账评估指定 SKU × 市场的合规门禁，'
            '返回 PASS 或 BLOCKED 及精确的缺失、过期、吊销与 30 天内到期预警原因。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'market_id': {'type': 'string', 'enum': list(market_profiles.MARKET_IDS)},
                'category': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'fulfillment_mode': {'type': 'string', 'minLength': 1, 'maxLength': 40},
                'entity_type': {'type': 'string', 'enum': sorted(market_profiles.ENTITY_TYPES)},
                'reputation_level': {'type': 'string', 'enum': sorted(market_profiles.REPUTATION_LEVELS)},
                'order_value_usd': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                'within_days': {'type': 'integer', 'minimum': 0, 'maximum': 365},
                'as_of_date': {'type': 'string', 'minLength': 10, 'maxLength': 10},
                'strict_expiring': {'type': 'boolean'},
            },
            'required': ['sku', 'market_id'],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': True,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
    {
        'name': 'commerce_compliance_vault_expiring',
        'description': (
            '只读列出指定天数（默认 30 天）内即将到期及已过期的未吊销合规证照清单（按到期日升序），'
            '供工作台预警与飞书告警消费；不发起外网推送。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'within_days': {'type': 'integer', 'minimum': 0, 'maximum': 365},
                'market_id': {'type': 'string', 'enum': list(market_profiles.MARKET_IDS)},
                'sku': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'include_expired': {'type': 'boolean'},
                'as_of_date': {'type': 'string', 'minLength': 10, 'maxLength': 10},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 500},
            },
            'required': [],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': True,
            'destructiveHint': False,
            'openWorldHint': False,
        },
    },
)

MCP_ANNOTATIONS: dict[str, dict[str, bool]] = {
    spec['name']: dict(spec['annotations']) for spec in TOOL_SPECS
}


def definitions(schema=None, string=None):
    """Return service.TOOLS-compatible ``(name, description, inputSchema)`` rows."""
    _ = string
    rows = []
    for spec in TOOL_SPECS:
        if schema is None:
            input_schema = copy.deepcopy(spec['inputSchema'])
        else:
            raw = spec['inputSchema']
            input_schema = schema(copy.deepcopy(raw['properties']), list(raw['required']))
        rows.append((spec['name'], spec['description'], input_schema))
    return rows


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _clean_text(value: Any, *, max_len: int, err: str) -> str:
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError(err)
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len:
        raise ValueError(err)
    return cleaned


def _validate_market_id(value: Any) -> str:
    cleaned = _clean_text(value, max_len=64, err='invalid_market_id').lower()
    if cleaned not in market_profiles.MARKETS:
        raise ValueError(f'unknown_market_id:{cleaned}')
    return cleaned


def _validate_cert_type(value: Any) -> str:
    cleaned = _clean_text(value, max_len=64, err='invalid_cert_type').upper()
    if not _CERT_TYPE_RE.fullmatch(cleaned):
        raise ValueError('invalid_cert_type')
    return cleaned


def _validate_sha256(value: Any, *, err: str) -> str:
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError(err)
    cleaned = value.strip()
    if not _SHA256_RE.fullmatch(cleaned):
        raise ValueError(err)
    return cleaned


def _validate_iso_date(value: Any, *, err: str) -> date:
    if type(value) is not str or _CONTROL_RE.search(value):
        raise ValueError(err)
    cleaned = value.strip()
    if not _DATE_RE.fullmatch(cleaned):
        raise ValueError(err)
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        raise ValueError(err) from None


def _resolve_as_of_date(as_of_date: Any) -> date:
    if as_of_date is None:
        return _today_utc()
    return _validate_iso_date(as_of_date, err='invalid_as_of_date')


def _validate_within_days(value: Any) -> int:
    if type(value) is not int or not (0 <= value <= 365):
        raise ValueError('invalid_within_days')
    return value


def _validate_limit(value: Any) -> int:
    if type(value) is not int or not (1 <= value <= 500):
        raise ValueError('invalid_limit')
    return value


def _validate_certificate_ref(cert_type: str, certificate_ref: Any) -> str:
    ref = _clean_text(certificate_ref, max_len=160, err='invalid_certificate_ref')
    if cert_type == 'HTS_10':
        if not _HS_CHARS_RE.fullmatch(ref) or re.search(r'[.\s-]{2,}', ref):
            raise ValueError('invalid_hts_10_code')
        digits = re.sub(r'[.\s-]', '', ref)
        if len(digits) != 10:
            raise ValueError('invalid_hts_10_code')
    elif cert_type == 'HS_CODE':
        if not _HS_CHARS_RE.fullmatch(ref) or re.search(r'[.\s-]{2,}', ref):
            raise ValueError('invalid_hs_code')
        digits = re.sub(r'[.\s-]', '', ref)
        if not (6 <= len(digits) <= 10):
            raise ValueError('invalid_hs_code')
    return ref


def _validate_metadata(metadata: Any) -> dict[str, Any]:
    if metadata is None:
        return {}
    if type(metadata) is not dict:
        raise ValueError('invalid_metadata')
    if len(metadata) > MAX_METADATA_KEYS:
        raise ValueError('invalid_metadata')
    cleaned: dict[str, Any] = {}
    for raw_key, raw_val in metadata.items():
        if type(raw_key) is not str or not _META_KEY_RE.fullmatch(raw_key):
            raise ValueError('invalid_metadata')
        lower_key = raw_key.lower()
        if any(tok in lower_key for tok in _FORBIDDEN_META_TOKENS):
            raise ValueError('compliance_metadata_secret_key_forbidden')
        if raw_val is None or type(raw_val) is bool:
            cleaned[raw_key] = raw_val
        elif type(raw_val) is int:
            if abs(raw_val) > 9_007_199_254_740_991:
                raise ValueError('invalid_metadata')
            cleaned[raw_key] = raw_val
        elif type(raw_val) is str:
            if len(raw_val) > 300 or _CONTROL_RE.search(raw_val):
                raise ValueError('invalid_metadata')
            cleaned[raw_key] = raw_val.strip()
        elif type(raw_val) is list:
            if len(raw_val) > 32:
                raise ValueError('invalid_metadata')
            items: list[str] = []
            for elem in raw_val:
                if type(elem) is not str or len(elem) > 120 or _CONTROL_RE.search(elem):
                    raise ValueError('invalid_metadata')
                items.append(elem.strip())
            cleaned[raw_key] = items
        else:
            raise ValueError('invalid_metadata')
    if len(encoded(cleaned).encode('utf-8')) > MAX_METADATA_BYTES:
        raise ValueError('invalid_metadata')
    return cleaned


def _serialize_catalog() -> list[dict[str, Any]]:
    return [
        {
            'code': item['code'],
            'label': item['label'],
            'region': item['region'],
            'aliases': list(item['aliases']),
            'expiry_recommended': bool(item['expiry_recommended']),
        }
        for item in CERT_CATALOG
    ]


def _classify_cert_status(
    *,
    issued_at: str,
    expires_at: str | None,
    revoked: bool,
    as_of: date,
    within_days: int,
) -> tuple[str, int | None]:
    """Classify a certificate record deterministically relative to ``as_of``."""
    days_remaining: int | None = None
    if expires_at is not None:
        exp_date = date.fromisoformat(expires_at)
        days_remaining = (exp_date - as_of).days
    if revoked:
        return 'REVOKED', days_remaining
    issued_date = date.fromisoformat(issued_at)
    if issued_date > as_of:
        return 'NOT_YET_EFFECTIVE', days_remaining
    if days_remaining is not None and days_remaining < 0:
        return 'EXPIRED', days_remaining
    if days_remaining is not None and days_remaining <= within_days:
        return 'EXPIRING_SOON', days_remaining
    return 'ACTIVE', days_remaining


def _compute_record_sha256(
    *,
    sku: str,
    market_id: str,
    cert_type: str,
    certificate_ref: str,
    evidence_sha256: str,
    issuer: str,
    issued_at: str,
    expires_at: str | None,
    revoked: bool,
    revocation_reason: str,
    metadata: dict[str, Any],
    revision: int,
) -> str:
    return digest({
        'sku': sku,
        'market_id': market_id,
        'cert_type': cert_type,
        'certificate_ref': certificate_ref,
        'evidence_sha256': evidence_sha256,
        'issuer': issuer,
        'issued_at': issued_at,
        'expires_at': expires_at,
        'revoked': revoked,
        'revocation_reason': revocation_reason,
        'metadata': metadata,
        'revision': revision,
    })


class ComplianceVault:
    """Durable SQLite SKU x Market compliance certificate ledger and gate evaluator."""

    _SELECT_COLS = (
        'cert_id, sku, market_id, cert_type, certificate_ref, evidence_sha256, '
        'issuer, issued_at, expires_at, revoked, revoked_at, revocation_reason, '
        'metadata_json, revision, record_sha256, actor, updated_at'
    )

    def __init__(self, core):
        self.core = core.core if hasattr(core, 'core') else core
        self._lock = threading.Lock()
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS compliance_vault_certs ('
                'cert_id TEXT PRIMARY KEY,'
                'sku TEXT NOT NULL,'
                'market_id TEXT NOT NULL,'
                'cert_type TEXT NOT NULL,'
                'certificate_ref TEXT NOT NULL,'
                'evidence_sha256 TEXT NOT NULL,'
                'issuer TEXT NOT NULL,'
                'issued_at TEXT NOT NULL,'
                'expires_at TEXT,'
                'revoked INTEGER NOT NULL DEFAULT 0,'
                'revoked_at TEXT,'
                'revocation_reason TEXT NOT NULL DEFAULT "",'
                'metadata_json TEXT NOT NULL DEFAULT "{}",'
                'revision INTEGER NOT NULL DEFAULT 1,'
                'record_sha256 TEXT NOT NULL,'
                'actor TEXT NOT NULL,'
                'updated_at TEXT NOT NULL,'
                'UNIQUE(sku, market_id, cert_type)'
                ')'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_cv_sku_market '
                'ON compliance_vault_certs(sku, market_id)'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_cv_market_expiry '
                'ON compliance_vault_certs(market_id, revoked, expires_at)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS compliance_vault_requests ('
                'idempotency_key TEXT PRIMARY KEY,'
                'request_sha256 TEXT NOT NULL,'
                'cert_id TEXT NOT NULL,'
                'response_json TEXT NOT NULL,'
                'created_at TEXT NOT NULL'
                ')'
            )

    @staticmethod
    def _row_to_item(row: tuple[Any, ...], *, as_of: date, within_days: int) -> dict[str, Any]:
        cert_type = row[3]
        issued_at = row[7]
        expires_at = row[8]
        revoked = bool(row[9])
        status, days_remaining = _classify_cert_status(
            issued_at=issued_at,
            expires_at=expires_at,
            revoked=revoked,
            as_of=as_of,
            within_days=within_days,
        )
        return {
            'cert_id': row[0],
            'sku': row[1],
            'market_id': row[2],
            'cert_type': cert_type,
            'cert_label': _CERT_LABEL_MAP.get(cert_type, cert_type),
            'certificate_ref': row[4],
            'evidence_sha256': row[5],
            'issuer': row[6],
            'issued_at': issued_at,
            'expires_at': expires_at,
            'days_remaining': days_remaining,
            'status': status,
            'revoked': revoked,
            'revoked_at': row[10],
            'revocation_reason': row[11],
            'metadata': json.loads(row[12]),
            'revision': int(row[13]),
            'record_sha256': row[14],
            'actor': row[15],
            'updated_at': row[16],
        }

    def upsert(
        self,
        *,
        sku: str,
        market_id: str,
        cert_type: str,
        certificate_ref: str,
        evidence_sha256: str,
        issuer: str,
        issued_at: str,
        confirmed: bool,
        idempotency_key: str,
        expires_at: str | None = None,
        revoked: bool = False,
        revocation_reason: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        expected_record_sha256: str | None = None,
        actor: str = 'operator',
        as_of_date: str | None = None,
    ) -> dict[str, Any]:
        """Atomically create, update, or revoke a SKU x Market certificate record."""
        if confirmed is not True:
            raise ValueError('confirmation_required')
        if type(revoked) is not bool:
            raise ValueError('invalid_revoked')

        clean_sku = _clean_text(sku, max_len=128, err='invalid_sku')
        clean_market = _validate_market_id(market_id)
        clean_type = _validate_cert_type(cert_type)
        clean_ref = _validate_certificate_ref(clean_type, certificate_ref)
        clean_evidence_sha = _validate_sha256(evidence_sha256, err='invalid_evidence_sha256')
        clean_issuer = _clean_text(issuer, max_len=160, err='invalid_issuer')
        issued_date = _validate_iso_date(issued_at, err='invalid_issued_at')
        clean_issued_at = issued_date.isoformat()

        clean_expires_at: str | None = None
        if expires_at is not None:
            exp_date = _validate_iso_date(expires_at, err='invalid_expires_at')
            if exp_date < issued_date:
                raise ValueError('compliance_expiry_before_issued')
            clean_expires_at = exp_date.isoformat()

        if revoked:
            clean_reason = _clean_text(revocation_reason, max_len=300, err='revocation_reason_required')
        else:
            if revocation_reason is not None and revocation_reason != '':
                raise ValueError('revocation_reason_requires_revoked')
            clean_reason = ''

        clean_metadata = _validate_metadata(metadata)
        clean_expected_sha: str | None = None
        if expected_record_sha256 is not None:
            clean_expected_sha = _validate_sha256(
                expected_record_sha256,
                err='invalid_expected_record_sha256',
            )
        clean_key = _clean_text(idempotency_key, max_len=160, err='invalid_idempotency_key')
        clean_actor = _clean_text(actor, max_len=80, err='invalid_actor')
        as_of = _resolve_as_of_date(as_of_date)

        cert_id = 'cvc_' + digest([clean_sku, clean_market, clean_type])[:24]
        request_sha = digest({
            'sku': clean_sku,
            'market_id': clean_market,
            'cert_type': clean_type,
            'certificate_ref': clean_ref,
            'evidence_sha256': clean_evidence_sha,
            'issuer': clean_issuer,
            'issued_at': clean_issued_at,
            'expires_at': clean_expires_at,
            'revoked': revoked,
            'revocation_reason': clean_reason,
            'metadata': clean_metadata,
            'expected_record_sha256': clean_expected_sha,
            'actor': clean_actor,
        })

        with self._lock:
            with self.core.atomic() as db:
                prev_req = db.execute(
                    'SELECT request_sha256, response_json FROM compliance_vault_requests '
                    'WHERE idempotency_key=?',
                    (clean_key,),
                ).fetchone()
                if prev_req is not None:
                    if hmac.compare_digest(prev_req[0], request_sha):
                        stored = json.loads(prev_req[1])
                        return {**stored, 'reused': True}
                    raise ValueError('idempotency_conflict')

                existing = db.execute(
                    f'SELECT {self._SELECT_COLS} FROM compliance_vault_certs '
                    'WHERE sku=? AND market_id=? AND cert_type=?',
                    (clean_sku, clean_market, clean_type),
                ).fetchone()

                now_ts = _now_iso()
                if existing is None:
                    if clean_expected_sha is not None:
                        raise ValueError('compliance_record_changed')
                    revision = 1
                    revoked_at = now_ts if revoked else None
                    action = 'revoked' if revoked else 'created'
                else:
                    if clean_expected_sha is None:
                        raise ValueError('compliance_expected_record_sha256_required')
                    if not hmac.compare_digest(existing[14], clean_expected_sha):
                        raise ValueError('compliance_record_changed')
                    revision = int(existing[13]) + 1
                    if revoked:
                        revoked_at = existing[10] if existing[9] and existing[10] else now_ts
                        action = 'revoked'
                    else:
                        revoked_at = None
                        action = 'updated'

                record_sha = _compute_record_sha256(
                    sku=clean_sku,
                    market_id=clean_market,
                    cert_type=clean_type,
                    certificate_ref=clean_ref,
                    evidence_sha256=clean_evidence_sha,
                    issuer=clean_issuer,
                    issued_at=clean_issued_at,
                    expires_at=clean_expires_at,
                    revoked=revoked,
                    revocation_reason=clean_reason,
                    metadata=clean_metadata,
                    revision=revision,
                )
                row = (
                    cert_id,
                    clean_sku,
                    clean_market,
                    clean_type,
                    clean_ref,
                    clean_evidence_sha,
                    clean_issuer,
                    clean_issued_at,
                    clean_expires_at,
                    int(revoked),
                    revoked_at,
                    clean_reason,
                    encoded(clean_metadata),
                    revision,
                    record_sha,
                    clean_actor,
                    now_ts,
                )
                if existing is None:
                    db.execute(
                        'INSERT INTO compliance_vault_certs VALUES '
                        '(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        row,
                    )
                else:
                    db.execute(
                        'UPDATE compliance_vault_certs SET '
                        'certificate_ref=?, evidence_sha256=?, issuer=?, issued_at=?, '
                        'expires_at=?, revoked=?, revoked_at=?, revocation_reason=?, '
                        'metadata_json=?, revision=?, record_sha256=?, actor=?, updated_at=? '
                        'WHERE cert_id=?',
                        (
                            clean_ref,
                            clean_evidence_sha,
                            clean_issuer,
                            clean_issued_at,
                            clean_expires_at,
                            int(revoked),
                            revoked_at,
                            clean_reason,
                            encoded(clean_metadata),
                            revision,
                            record_sha,
                            clean_actor,
                            now_ts,
                            cert_id,
                        ),
                    )

                item = self._row_to_item(row, as_of=as_of, within_days=30)
                response = {
                    'schema': SCHEMA_UPSERT,
                    'action': action,
                    'reused': False,
                    'idempotency_key': clean_key,
                    'item': item,
                    'persisted': True,
                    'external_execution_allowed': False,
                }
                db.execute(
                    'INSERT INTO compliance_vault_requests VALUES (?,?,?,?,?)',
                    (clean_key, request_sha, cert_id, encoded(response), now_ts),
                )
                return response

    def list_certs(
        self,
        *,
        sku: str | None = None,
        market_id: str | None = None,
        cert_type: str | None = None,
        include_revoked: bool = True,
        within_days: int = 30,
        as_of_date: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Read-only listing and status summary of compliance vault certificates."""
        clean_sku = None if sku is None else _clean_text(sku, max_len=128, err='invalid_sku')
        clean_market = None if market_id is None else _validate_market_id(market_id)
        clean_type = None if cert_type is None else _validate_cert_type(cert_type)
        if type(include_revoked) is not bool:
            raise ValueError('invalid_include_revoked')
        days_window = _validate_within_days(within_days)
        as_of = _resolve_as_of_date(as_of_date)
        max_rows = _validate_limit(limit)

        clauses: list[str] = []
        params: list[Any] = []
        if clean_sku is not None:
            clauses.append('sku=?')
            params.append(clean_sku)
        if clean_market is not None:
            clauses.append('market_id=?')
            params.append(clean_market)
        if clean_type is not None:
            clauses.append('cert_type=?')
            params.append(clean_type)
        if not include_revoked:
            clauses.append('revoked=0')

        where_sql = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        with self.core.db() as db:
            rows = db.execute(
                f'SELECT {self._SELECT_COLS} FROM compliance_vault_certs{where_sql} '
                'ORDER BY updated_at DESC, sku ASC, market_id ASC, cert_type ASC',
                tuple(params),
            ).fetchall()

        all_items = [self._row_to_item(r, as_of=as_of, within_days=days_window) for r in rows]
        summary = {
            'total': len(all_items),
            'active_count': sum(1 for i in all_items if i['status'] == 'ACTIVE'),
            'expiring_soon_count': sum(1 for i in all_items if i['status'] == 'EXPIRING_SOON'),
            'expired_count': sum(1 for i in all_items if i['status'] == 'EXPIRED'),
            'revoked_count': sum(1 for i in all_items if i['status'] == 'REVOKED'),
            'not_yet_effective_count': sum(1 for i in all_items if i['status'] == 'NOT_YET_EFFECTIVE'),
        }
        truncated = len(all_items) > max_rows
        page_items = all_items[:max_rows]

        return {
            'schema': SCHEMA_LIST,
            'as_of_date': as_of.isoformat(),
            'within_days': days_window,
            'filters': {
                'sku': clean_sku,
                'market_id': clean_market,
                'cert_type': clean_type,
                'include_revoked': include_revoked,
            },
            'count': len(page_items),
            'truncated': truncated,
            'summary': summary,
            'items': page_items,
            'cert_catalog': _serialize_catalog(),
            'read_only': True,
            'external_execution_allowed': False,
        }

    def expiring(
        self,
        within_days: int = 30,
        *,
        market_id: str | None = None,
        sku: str | None = None,
        include_expired: bool = True,
        as_of_date: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return non-revoked certificates expiring within ``within_days`` (and optionally already expired)."""
        days_window = _validate_within_days(within_days)
        clean_market = None if market_id is None else _validate_market_id(market_id)
        clean_sku = None if sku is None else _clean_text(sku, max_len=128, err='invalid_sku')
        if type(include_expired) is not bool:
            raise ValueError('invalid_include_expired')
        as_of = _resolve_as_of_date(as_of_date)
        max_rows = _validate_limit(limit)

        cutoff_iso = (as_of + timedelta(days=days_window)).isoformat()
        clauses = ['revoked=0', 'expires_at IS NOT NULL', 'expires_at<=?']
        params: list[Any] = [cutoff_iso]
        if not include_expired:
            clauses.append('expires_at>=?')
            params.append(as_of.isoformat())
        if clean_market is not None:
            clauses.append('market_id=?')
            params.append(clean_market)
        if clean_sku is not None:
            clauses.append('sku=?')
            params.append(clean_sku)

        where_sql = ' WHERE ' + ' AND '.join(clauses)
        with self.core.db() as db:
            rows = db.execute(
                f'SELECT {self._SELECT_COLS} FROM compliance_vault_certs{where_sql} '
                'ORDER BY expires_at ASC, sku ASC, market_id ASC, cert_type ASC',
                tuple(params),
            ).fetchall()

        allowed_statuses = ('EXPIRED', 'EXPIRING_SOON') if include_expired else ('EXPIRING_SOON',)
        matched = [
            item
            for item in (self._row_to_item(r, as_of=as_of, within_days=days_window) for r in rows)
            if item['status'] in allowed_statuses
        ]
        expired_count = sum(1 for item in matched if item['status'] == 'EXPIRED')
        expiring_soon_count = sum(1 for item in matched if item['status'] == 'EXPIRING_SOON')
        truncated = len(matched) > max_rows
        page = matched[:max_rows]

        return {
            'schema': SCHEMA_EXPIRING,
            'as_of_date': as_of.isoformat(),
            'within_days': days_window,
            'include_expired': include_expired,
            'filters': {
                'sku': clean_sku,
                'market_id': clean_market,
            },
            'count': len(page),
            'expired_count': expired_count,
            'expiring_soon_count': expiring_soon_count,
            'truncated': truncated,
            'items': page,
            'read_only': True,
            'external_execution_allowed': False,
        }

    def evaluate_gate(
        self,
        sku: str,
        market: str,
        *,
        category: str = 'general',
        fulfillment_mode: str | None = None,
        entity_type: str | None = None,
        reputation_level: str | None = None,
        order_value_usd: Any = None,
        within_days: int = 30,
        as_of_date: str | None = None,
        strict_expiring: bool = False,
    ) -> dict[str, Any]:
        """Evaluate compliance gate for ``(sku, market)`` using ``market_profiles`` rules.

        Returns ``PASS`` or ``BLOCKED`` with exact missing, expired, revoked,
        not-yet-effective, and expiring-within-window details. Strictly read-only.
        """
        clean_sku = _clean_text(sku, max_len=128, err='invalid_sku')
        clean_market = _validate_market_id(market)
        profile = market_profiles.MARKETS[clean_market]
        mode = fulfillment_mode if fulfillment_mode is not None else profile['fulfillment_modes'][0]
        days_window = _validate_within_days(within_days)
        as_of = _resolve_as_of_date(as_of_date)
        if type(strict_expiring) is not bool:
            raise ValueError('invalid_strict_expiring')

        # Baseline preflight with zero certs validates category/fulfillment_mode/entity/reputation upfront
        # and gives the authoritative mandatory gates for this market/category/mode.
        baseline = market_profiles.compliance_preflight(
            clean_market,
            category,
            mode,
            declared_certs=[],
            entity_type=entity_type,
            order_value_usd=order_value_usd,
            reputation_level=reputation_level,
        )
        baseline_missing = {
            g['code'] for g in baseline['mandatory_gates'] if g['status'] == 'MISSING'
        }

        with self.core.db() as db:
            rows = db.execute(
                f'SELECT {self._SELECT_COLS} FROM compliance_vault_certs '
                'WHERE sku=? AND market_id=? ORDER BY cert_type ASC',
                (clean_sku, clean_market),
            ).fetchall()

        items = [self._row_to_item(r, as_of=as_of, within_days=days_window) for r in rows]

        def gates_matched_by(cert_type: str) -> list[str]:
            if not baseline_missing:
                return []
            probe = market_profiles.compliance_preflight(
                clean_market,
                category,
                mode,
                declared_certs=[cert_type],
                entity_type=entity_type,
                order_value_usd=order_value_usd,
                reputation_level=reputation_level,
            )
            probe_met = {g['code'] for g in probe['mandatory_gates'] if g['status'] == 'MET'}
            return sorted(baseline_missing & probe_met)

        active_items: list[dict[str, Any]] = []
        expired_certs: list[dict[str, Any]] = []
        revoked_certs: list[dict[str, Any]] = []
        not_yet_effective_certs: list[dict[str, Any]] = []
        expiring_soon: list[dict[str, Any]] = []

        for item in items:
            matched_gates = gates_matched_by(item['cert_type'])
            required_for_gate = bool(matched_gates)
            status = item['status']
            if status in ('ACTIVE', 'EXPIRING_SOON'):
                active_items.append(item)
                if status == 'EXPIRING_SOON':
                    expiring_soon.append({
                        'cert_id': item['cert_id'],
                        'cert_type': item['cert_type'],
                        'certificate_ref': item['certificate_ref'],
                        'expires_at': item['expires_at'],
                        'days_remaining': item['days_remaining'],
                        'required_for_gate': required_for_gate,
                        'gate_codes': matched_gates,
                    })
            elif status == 'EXPIRED':
                expired_certs.append({
                    'cert_id': item['cert_id'],
                    'cert_type': item['cert_type'],
                    'certificate_ref': item['certificate_ref'],
                    'expires_at': item['expires_at'],
                    'days_remaining': item['days_remaining'],
                    'required_for_gate': required_for_gate,
                    'gate_codes': matched_gates,
                })
            elif status == 'REVOKED':
                revoked_certs.append({
                    'cert_id': item['cert_id'],
                    'cert_type': item['cert_type'],
                    'certificate_ref': item['certificate_ref'],
                    'revoked_at': item['revoked_at'],
                    'revocation_reason': item['revocation_reason'],
                    'required_for_gate': required_for_gate,
                    'gate_codes': matched_gates,
                })
            elif status == 'NOT_YET_EFFECTIVE':
                not_yet_effective_certs.append({
                    'cert_id': item['cert_id'],
                    'cert_type': item['cert_type'],
                    'certificate_ref': item['certificate_ref'],
                    'issued_at': item['issued_at'],
                    'expires_at': item['expires_at'],
                    'required_for_gate': required_for_gate,
                    'gate_codes': matched_gates,
                })

        active_cert_types = sorted({i['cert_type'] for i in active_items})
        preflight = market_profiles.compliance_preflight(
            clean_market,
            category,
            mode,
            declared_certs=active_cert_types,
            entity_type=entity_type,
            order_value_usd=order_value_usd,
            reputation_level=reputation_level,
        )

        missing_certs = [
            g['code'] for g in preflight['mandatory_gates'] if g['status'] == 'MISSING'
        ]
        missing_set = set(missing_certs)

        blocking_reasons: list[str] = []
        for reason in preflight['blocking_reasons']:
            if reason not in blocking_reasons:
                blocking_reasons.append(reason)

        for entry in expired_certs:
            if entry['required_for_gate'] and any(g in missing_set for g in entry['gate_codes']):
                blocking_reasons.append(f"expired_cert:{entry['cert_type']}")
        for entry in revoked_certs:
            if entry['required_for_gate'] and any(g in missing_set for g in entry['gate_codes']):
                blocking_reasons.append(f"revoked_cert:{entry['cert_type']}")
        for entry in not_yet_effective_certs:
            if entry['required_for_gate'] and any(g in missing_set for g in entry['gate_codes']):
                blocking_reasons.append(f"not_yet_effective_cert:{entry['cert_type']}")

        for code in missing_certs:
            blocking_reasons.append(f'missing_cert:{code}')

        strict_missing: set[str] = set()
        if strict_expiring and expiring_soon:
            non_expiring_active = sorted({
                i['cert_type'] for i in active_items if i['status'] == 'ACTIVE'
            })
            check_strict = market_profiles.compliance_preflight(
                clean_market,
                category,
                mode,
                declared_certs=non_expiring_active,
                entity_type=entity_type,
                order_value_usd=order_value_usd,
                reputation_level=reputation_level,
            )
            strict_missing = {
                g['code'] for g in check_strict['mandatory_gates'] if g['status'] == 'MISSING'
            }

        expiring_reasons: list[str] = []
        for entry in expiring_soon:
            code_reason = f"expiring_within_{days_window}d:{entry['cert_type']}:{entry['days_remaining']}d"
            expiring_reasons.append(code_reason)
            if strict_expiring and any(g in strict_missing for g in entry['gate_codes']):
                blocking_reasons.append(code_reason)

        has_hard_block = (
            bool(preflight['blocking_reasons'])
            or any(g['status'] == 'BLOCKED' for g in preflight['mandatory_gates'])
        )
        gate_status = 'BLOCKED' if (has_hard_block or bool(blocking_reasons)) else 'PASS'

        return {
            'schema': SCHEMA_GATE,
            'sku': clean_sku,
            'market_id': clean_market,
            'platform': preflight['platform'],
            'region': preflight['region'],
            'category': preflight['category'],
            'fulfillment_mode': preflight['fulfillment_mode'],
            'entity_type': preflight['entity_type'],
            'as_of_date': as_of.isoformat(),
            'within_days': days_window,
            'status': gate_status,
            'preflight_status': preflight['status'],
            'active_certs': active_cert_types,
            'missing_certs': missing_certs,
            'expired_certs': expired_certs,
            'revoked_certs': revoked_certs,
            'not_yet_effective_certs': not_yet_effective_certs,
            'expiring_soon': expiring_soon,
            'blocking_reasons': blocking_reasons,
            'expiring_reasons': expiring_reasons,
            'mandatory_gates': preflight['mandatory_gates'],
            'conditional_gates': preflight['conditional_gates'],
            'risk_warnings': preflight['risk_warnings'],
            'vault_record_count': len(items),
            'read_only': True,
            'external_execution_allowed': False,
        }

    def invoke(
        self,
        name: str,
        args: Mapping[str, Any] | None = None,
        *,
        actor: str = 'operator',
    ) -> dict[str, Any]:
        """Wave 2 MCP/service dispatcher for Compliance Vault tools."""
        payload = {} if args is None else args
        if type(payload) is not dict:
            raise ValueError('invalid_arguments')

        if name == 'commerce_compliance_vault_get':
            allowed = {
                'sku',
                'market_id',
                'cert_type',
                'include_revoked',
                'within_days',
                'as_of_date',
                'limit',
            }
            if set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.list_certs(
                sku=payload.get('sku'),
                market_id=payload.get('market_id'),
                cert_type=payload.get('cert_type'),
                include_revoked=payload.get('include_revoked', True),
                within_days=payload.get('within_days', 30),
                as_of_date=payload.get('as_of_date'),
                limit=payload.get('limit', 100),
            )

        if name == 'commerce_compliance_vault_upsert':
            required = {
                'sku',
                'market_id',
                'cert_type',
                'certificate_ref',
                'evidence_sha256',
                'issuer',
                'issued_at',
                'confirmed',
                'idempotency_key',
            }
            allowed = required | {
                'expires_at',
                'revoked',
                'revocation_reason',
                'metadata',
                'expected_record_sha256',
                'actor',
                'as_of_date',
            }
            if not required.issubset(payload) or set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.upsert(
                sku=payload['sku'],
                market_id=payload['market_id'],
                cert_type=payload['cert_type'],
                certificate_ref=payload['certificate_ref'],
                evidence_sha256=payload['evidence_sha256'],
                issuer=payload['issuer'],
                issued_at=payload['issued_at'],
                confirmed=payload['confirmed'],
                idempotency_key=payload['idempotency_key'],
                expires_at=payload.get('expires_at'),
                revoked=payload.get('revoked', False),
                revocation_reason=payload.get('revocation_reason'),
                metadata=payload.get('metadata'),
                expected_record_sha256=payload.get('expected_record_sha256'),
                actor=payload.get('actor', actor),
                as_of_date=payload.get('as_of_date'),
            )

        if name == 'commerce_compliance_gate_evaluate':
            required = {'sku', 'market_id'}
            allowed = required | {
                'category',
                'fulfillment_mode',
                'entity_type',
                'reputation_level',
                'order_value_usd',
                'within_days',
                'as_of_date',
                'strict_expiring',
            }
            if not required.issubset(payload) or set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.evaluate_gate(
                payload['sku'],
                payload['market_id'],
                category=payload.get('category', 'general'),
                fulfillment_mode=payload.get('fulfillment_mode'),
                entity_type=payload.get('entity_type'),
                reputation_level=payload.get('reputation_level'),
                order_value_usd=payload.get('order_value_usd'),
                within_days=payload.get('within_days', 30),
                as_of_date=payload.get('as_of_date'),
                strict_expiring=payload.get('strict_expiring', False),
            )

        if name == 'commerce_compliance_vault_expiring':
            allowed = {
                'within_days',
                'market_id',
                'sku',
                'include_expired',
                'as_of_date',
                'limit',
            }
            if set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.expiring(
                within_days=payload.get('within_days', 30),
                market_id=payload.get('market_id'),
                sku=payload.get('sku'),
                include_expired=payload.get('include_expired', True),
                as_of_date=payload.get('as_of_date'),
                limit=payload.get('limit', 100),
            )

        raise ValueError('unknown_compliance_vault_tool')


def invoke(
    name: str,
    args: Mapping[str, Any] | None = None,
    *,
    vault: ComplianceVault,
    actor: str = 'operator',
) -> dict[str, Any]:
    """Module-level Wave 2 dispatcher delegating to a ``ComplianceVault``."""
    if not isinstance(vault, ComplianceVault):
        raise ValueError('invalid_compliance_vault')
    return vault.invoke(name, args, actor=actor)
