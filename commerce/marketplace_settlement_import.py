"""Confirmed multi-platform settlement import bridge into local ledger.

Bridges read-only offline export parsing from ``marketplace_adapters`` (Amazon
SP-API TSV/CSV, TikTok Shop CSV/JSON, Mercado Libre CSV/JSON) into durable
``SettlementReconciliation`` batches and audit history in SQLite.

Security and accounting invariants:
- Fail-closed confirmation gate: ``confirmed`` must be strictly ``True`` and
  ``expected_content_sha256`` must match the raw export payload SHA-256.
- Strict idempotency and duplicate-booking protection: replaying the same
  ``idempotency_key`` with an identical request returns the existing receipt
  (``reused=True``); reusing the key with conflicting parameters raises
  ``ValueError('idempotency_conflict')``; importing identical content for the
  same ``(platform, market, store_ref, synthetic)`` under a different key
  deterministically returns the existing receipt (``already_imported=True``)
  so ledger amounts never double-count.
- Atomic persistence boundary: downstream ledger writes and the durable
  ``marketplace_settlement_imports`` record commit together inside one SQLite
  transaction (``Core.atomic()``) so any downstream failure rolls back cleanly
  with zero orphaned rows.
- Exact ``Decimal`` strings everywhere; zero raw CSV/TSV/JSON or buyer PII is
  echoed in import receipts or history readback; ``external_execution_allowed``
  is always ``False``.
"""
from __future__ import annotations

import copy
import csv
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import io
import json
import re
import threading
import time
from typing import Any, Callable, Mapping

from business_workflows.store import digest, encoded
from marketplace_adapters import (
    ADAPTERS,
    MAX_EXPORT_BYTES,
    parse_settlement_export,
)
import settlement_reconciliation as sr_mod

SCHEMA = 'commerce-marketplace-settlement-import-v1'
HISTORY_SCHEMA = 'commerce-marketplace-settlement-history-v1'

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_MARKET_RE = re.compile(r'^[A-Z]{2}$')

_CANONICAL_COLUMNS: tuple[str, ...] = (
    'entry_id',
    'order_id',
    'line_id',
    'category',
    'occurred_at',
    'amount',
    'currency',
    'description',
    'document_ref',
    'settlement_ref',
)
_CANONICAL_INDEXES: dict[str, int] = {
    name: idx for idx, name in enumerate(_CANONICAL_COLUMNS)
}
_CANONICAL_MAPPING: dict[str, str] = {
    name: name for name in _CANONICAL_COLUMNS
}

READ_ONLY = frozenset({
    'commerce_marketplace_export_history',
})

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_marketplace_export_import',
        'description': (
            '按已核对的 content_sha256 与显式确认，将 Amazon/TikTok/Mercado Libre '
            '结算导出原子导入本机对账账本；强幂等防重复记账，不发起外网写操作。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'platform': {'type': 'string', 'enum': ['amazon', 'tiktok', 'mercado']},
                'market': {'type': 'string', 'pattern': r'^[A-Z]{2}$'},
                'content': {'type': 'string', 'minLength': 1, 'maxLength': MAX_EXPORT_BYTES},
                'store_ref': {'type': 'string', 'minLength': 1, 'maxLength': 100},
                'expected_content_sha256': {'type': 'string', 'pattern': r'^[0-9a-f]{64}$'},
                'confirmed': {'type': 'boolean'},
                'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'format': {'type': 'string', 'enum': ['auto', 'tsv', 'csv', 'json']},
                'synthetic': {'type': 'boolean'},
                'occurred_at_fallback': {'type': 'string', 'minLength': 10, 'maxLength': 40},
                'actor': {'type': 'string', 'minLength': 1, 'maxLength': 80},
            },
            'required': [
                'platform',
                'market',
                'content',
                'store_ref',
                'expected_content_sha256',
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
        'name': 'commerce_marketplace_export_history',
        'description': (
            '只读查询已确认导入本机账本的多平台结算批次历史（按平台/市场/店铺筛选）；'
            '不回显原始 CSV 或买家 PII。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'platform': {'type': 'string', 'enum': ['amazon', 'tiktok', 'mercado']},
                'market': {'type': 'string', 'pattern': r'^[A-Z]{2}$'},
                'store_ref': {'type': 'string', 'minLength': 1, 'maxLength': 100},
                'synthetic': {'type': 'boolean'},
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


def _encoded(value: Any) -> str:
    return encoded(value)


def _clean_text(value: Any, *, max_len: int, err: str) -> str:
    if type(value) is not str:
        raise ValueError(err)
    if _CONTROL_RE.search(value):
        raise ValueError(err)
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len:
        raise ValueError(err)
    return cleaned


def _validate_sha256(value: Any) -> str:
    if type(value) is not str:
        raise ValueError('invalid_expected_content_sha256')
    if _CONTROL_RE.search(value):
        raise ValueError('invalid_expected_content_sha256')
    cleaned = value.strip()
    if not _SHA256_RE.fullmatch(cleaned):
        raise ValueError('invalid_expected_content_sha256')
    return cleaned


def _validate_occurred_at_fallback(value: Any) -> str | None:
    if value is None:
        return None
    if type(value) is not str:
        raise ValueError('invalid_occurred_at_fallback')
    if _CONTROL_RE.search(value):
        raise ValueError('invalid_occurred_at_fallback')
    cleaned = value.strip()
    if not cleaned:
        raise ValueError('invalid_occurred_at_fallback')
    try:
        return sr_mod._time(cleaned)
    except ValueError:
        raise ValueError('invalid_occurred_at_fallback') from None


def _scoped_entry_id(raw_entry_id: str, content_sha256: str) -> str:
    """Scope parsed line entry_id with export hash prefix to avoid cross-batch collisions."""
    suffix = '-' + content_sha256[:12]
    base = raw_entry_id.strip()
    max_base = 128 - len(suffix)
    if len(base) > max_base:
        base_hash = digest(base)[:12]
        base = base[: max_base - 13] + '-' + base_hash
    return base + suffix


def _summarize_entries(entries: list[dict[str, Any]]) -> tuple[list[str], dict[str, dict[str, str]]]:
    """Compute exact Decimal totals grouped by (currency, category) from validated entries."""
    grouped: dict[tuple[str, str], Decimal] = {}
    for entry in entries:
        key = (entry['currency'], entry['category'])
        grouped[key] = grouped.get(key, Decimal('0')) + Decimal(entry['amount'])
    totals: dict[str, dict[str, str]] = {}
    for currency, category in sorted(grouped):
        totals.setdefault(currency, {})[category] = format(grouped[(currency, category)], 'f')
    return sorted(totals.keys()), totals


def _normalize_entries(
    lines: list[dict[str, Any]],
    content_sha256: str,
    occurred_at_fallback: str | None,
) -> list[dict[str, Any]]:
    """Validate and convert adapter lines into authoritative SettlementReconciliation entries."""
    entries: list[dict[str, Any]] = []
    seen_ids: dict[str, str] = {}
    for line in lines:
        raw_entry_id = str(line.get('entry_id') or '').strip()
        if not raw_entry_id:
            raise ValueError('settlement_invalid_ENTRY_ID')
        occurred_at = str(line.get('occurred_at') or '').strip()
        if not occurred_at:
            if occurred_at_fallback is None:
                raise ValueError('export_missing_occurred_at')
            occurred_at = occurred_at_fallback
        entry_id = _scoped_entry_id(raw_entry_id, content_sha256)
        row = [
            entry_id,
            str(line.get('order_id') or ''),
            str(line.get('line_id') or ''),
            str(line.get('category') or ''),
            occurred_at,
            str(line.get('amount') or ''),
            str(line.get('currency') or ''),
            str(line.get('description') or ''),
            str(line.get('document_ref') or ''),
            str(line.get('settlement_ref') or ''),
        ]
        entry = sr_mod._entry(row, _CANONICAL_INDEXES, _CANONICAL_MAPPING)
        encoded_entry = _encoded(entry)
        prev = seen_ids.get(entry['entry_id'])
        if prev is not None:
            if prev != encoded_entry:
                raise ValueError('settlement_entry_identity_conflict')
            continue
        seen_ids[entry['entry_id']] = encoded_entry
        entries.append(entry)
    if not entries:
        raise ValueError('export_no_valid_lines')
    return entries


def _entries_to_csv(entries: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(_CANONICAL_COLUMNS)
    for entry in entries:
        writer.writerow([entry.get(col, '') for col in _CANONICAL_COLUMNS])
    return buf.getvalue()


def _extract_batch_id(result: Any) -> str:
    candidate: Any = None
    if isinstance(result, str):
        candidate = result
    elif isinstance(result, Mapping):
        for key in ('settlement_batch_id', 'batch_id', 'id'):
            if result.get(key) is not None:
                candidate = result.get(key)
                break
    return _clean_text(candidate, max_len=160, err='invalid_settlement_batch_id')


class MarketplaceSettlementImporter:
    """Durable confirmed-import bridge from multi-platform exports to local settlement ledger."""

    def __init__(self, core, settlement_reconciliation=None):
        self.core = core
        self.settlement_reconciliation = settlement_reconciliation
        self._lock = threading.Lock()
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS marketplace_settlement_imports ('
                'import_id TEXT PRIMARY KEY,'
                'platform TEXT NOT NULL,'
                'market TEXT NOT NULL,'
                'store_ref TEXT NOT NULL,'
                'content_sha256 TEXT NOT NULL,'
                'idempotency_key TEXT UNIQUE NOT NULL,'
                'line_count INTEGER NOT NULL,'
                'currencies_json TEXT NOT NULL,'
                'totals_json TEXT NOT NULL,'
                'settlement_batch_id TEXT NOT NULL,'
                'actor TEXT NOT NULL,'
                'imported_at TEXT NOT NULL,'
                'synthetic INTEGER NOT NULL DEFAULT 0,'
                'format TEXT NOT NULL DEFAULT "",'
                'request_sha256 TEXT NOT NULL DEFAULT ""'
                ')'
            )
            db.execute(
                'CREATE UNIQUE INDEX IF NOT EXISTS idx_mp_settlement_scope_sha '
                'ON marketplace_settlement_imports('
                'platform, market, store_ref, content_sha256, synthetic'
                ')'
            )
            db.execute(
                'CREATE INDEX IF NOT EXISTS idx_mp_settlement_imported_at '
                'ON marketplace_settlement_imports(imported_at DESC)'
            )

    @staticmethod
    def _row_to_item(row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            'import_id': row[0],
            'platform': row[1],
            'market': row[2],
            'store_ref': row[3],
            'content_sha256': row[4],
            'idempotency_key': row[5],
            'line_count': int(row[6]),
            'currencies': json.loads(row[7]),
            'totals': json.loads(row[8]),
            'settlement_batch_id': row[9],
            'actor': row[10],
            'imported_at': row[11],
            'synthetic': bool(row[12]),
            'format': row[13],
        }

    @classmethod
    def _row_to_receipt(
        cls,
        row: tuple[Any, ...],
        *,
        reused: bool,
        already_imported: bool,
        dedup_reason: str | None,
    ) -> dict[str, Any]:
        item = cls._row_to_item(row)
        return {
            'schema': SCHEMA,
            **item,
            'reused': reused,
            'already_imported': already_imported,
            'dedup_reason': dedup_reason,
            'persisted': True,
            'currency_conversion': False,
            'external_execution_allowed': False,
        }

    def _persist_into_local_settlement(
        self,
        db,
        *,
        scope: dict[str, str],
        synthetic: bool,
        filename: str,
        content_sha256: str,
        entries: list[dict[str, Any]],
    ) -> str:
        """Persist confirmed batch and lines atomically on the active Core SQLite transaction."""
        sr_mod._scope(scope)
        body = {
            'filename': filename,
            'content_sha256': content_sha256,
            'scope': scope,
            'synthetic': synthetic,
            'field_mapping': dict(_CANONICAL_MAPPING),
        }
        batch_sha = digest(body)
        batch_id = 'settlement_' + batch_sha[:24]

        existing_batch = db.execute(
            'SELECT sha256, status FROM settlement_batches WHERE id=?',
            (batch_id,),
        ).fetchone()
        if existing_batch is not None:
            raise ValueError('settlement_batch_conflict')

        scope_key = digest([scope, synthetic])
        accepted = 0
        duplicates = 0

        document = {
            **body,
            'row_count': len(entries),
            'valid': entries,
            'errors': [],
            'preview_duplicates': 0,
        }
        db.execute(
            'INSERT INTO settlement_batches VALUES (?,?,?,?,NULL,?)',
            (batch_id, batch_sha, _encoded(document), 'preview', time.time()),
        )

        for entry in entries:
            entry_key = digest(entry['entry_id'])
            old = db.execute(
                'SELECT l.document, a.settlement_ref FROM settlement_lines l '
                'LEFT JOIN settlement_line_allocations a USING (scope_key, entry_key) '
                'WHERE l.scope_key=? AND l.entry_key=?',
                (scope_key, entry_key),
            ).fetchone()
            if old is not None:
                recorded = json.loads(old[0])
                if recorded == entry or (old[1] and {**recorded, 'settlement_ref': old[1]} == entry):
                    duplicates += 1
                    continue
                if (
                    not old[1]
                    and 'settlement_ref' not in recorded
                    and entry.get('settlement_ref')
                    and recorded == {k: v for k, v in entry.items() if k != 'settlement_ref'}
                ):
                    db.execute(
                        'INSERT INTO settlement_line_allocations VALUES (?,?,?,?)',
                        (scope_key, entry_key, batch_id, entry['settlement_ref']),
                    )
                    accepted += 1
                    continue
                raise ValueError('settlement_existing_entry_conflict')
            db.execute(
                'INSERT INTO settlement_lines VALUES (?,?,?,?)',
                (scope_key, entry_key, batch_id, _encoded(entry)),
            )
            accepted += 1

        receipt = {
            'accepted_count': accepted,
            'duplicate_count': duplicates,
            'quarantined_count': 0,
            'quarantined': [],
            'preview_truncated': len(entries) > 50,
        }
        db.execute(
            'UPDATE settlement_batches SET status=?, receipt=? WHERE id=?',
            ('confirmed', _encoded(receipt), batch_id),
        )
        return batch_id

    def _persist_into_duck_typed_settlement(
        self,
        *,
        scope: dict[str, str],
        synthetic: bool,
        filename: str,
        entries: list[dict[str, Any]],
        idempotency_key: str,
    ) -> str:
        """Fallback adapter for custom/mock SettlementReconciliation objects not sharing self.core."""
        csv_text = _entries_to_csv(entries)
        key_digest = digest(idempotency_key)[:32]
        preview = self.settlement_reconciliation.preview(
            filename,
            csv_text,
            scope,
            synthetic,
            dict(_CANONICAL_MAPPING),
            f'mpimp-preview-{key_digest}',
        )
        confirmed = self.settlement_reconciliation.confirm(
            preview['id'],
            preview['sha256'],
            True,
            f'mpimp-confirm-{key_digest}',
        )
        return _extract_batch_id(confirmed)

    def import_export(
        self,
        platform: str,
        market: str,
        content: str | bytes,
        *,
        store_ref: str,
        expected_content_sha256: str,
        confirmed: bool,
        idempotency_key: str,
        fmt: str = 'auto',
        actor: str = 'operator',
        synthetic: bool = False,
        occurred_at_fallback: str | None = None,
        importer: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        """Confirm and atomically persist a parsed multi-platform settlement export."""
        if confirmed is not True:
            raise ValueError('confirmation_required')
        if type(synthetic) is not bool:
            raise ValueError('invalid_synthetic_mode')
        clean_store_ref = _clean_text(store_ref, max_len=100, err='invalid_store_ref')
        clean_key = _clean_text(idempotency_key, max_len=160, err='invalid_idempotency_key')
        expected_sha = _validate_sha256(expected_content_sha256)
        clean_actor = _clean_text(actor, max_len=80, err='invalid_actor')
        clean_fallback = _validate_occurred_at_fallback(occurred_at_fallback)
        if type(fmt) is not str:
            raise ValueError('export_unsupported_format')
        if importer is not None and not callable(importer):
            raise ValueError('invalid_importer')

        if isinstance(content, bytes):
            raw_bytes = content
        elif isinstance(content, str):
            try:
                raw_bytes = content.encode('utf-8')
            except UnicodeEncodeError:
                raise ValueError('export_invalid_utf8') from None
        else:
            raise ValueError('export_content_invalid')
        if len(raw_bytes) > MAX_EXPORT_BYTES:
            raise ValueError('export_payload_too_large')
        if not raw_bytes.strip():
            raise ValueError('export_content_empty')
        raw_sha = hashlib.sha256(raw_bytes).hexdigest()
        if not hmac.compare_digest(raw_sha, expected_sha):
            raise ValueError('content_sha256_mismatch')

        parsed = parse_settlement_export(platform, market, content, fmt=fmt)
        actual_sha = parsed['content_sha256']
        if not hmac.compare_digest(actual_sha, expected_sha):
            raise ValueError('content_sha256_mismatch')
        if parsed['line_count'] <= 0 or not parsed['settlement_lines']:
            raise ValueError('export_no_valid_lines')

        plat = parsed['platform']
        mkt = parsed['market']
        detected_fmt = parsed['format']
        scope = {
            'platform': plat,
            'store_ref': clean_store_ref,
            'market': mkt,
        }
        sr_mod._scope(scope)
        entries = _normalize_entries(parsed['settlement_lines'], actual_sha, clean_fallback)
        currencies, totals = _summarize_entries(entries)
        filename = f'marketplace-{plat}-{mkt.lower()}-{actual_sha[:12]}.csv'
        request_sha = digest({
            'platform': plat,
            'market': mkt,
            'store_ref': clean_store_ref,
            'content_sha256': actual_sha,
            'synthetic': synthetic,
            'occurred_at_fallback': clean_fallback or '',
        })
        import_id = 'mpimp_' + digest([plat, mkt, clean_store_ref, actual_sha, synthetic])[:24]

        select_cols = (
            'import_id, platform, market, store_ref, content_sha256, idempotency_key, '
            'line_count, currencies_json, totals_json, settlement_batch_id, actor, '
            'imported_at, synthetic, format, request_sha256'
        )

        with self._lock:
            with self.core.atomic() as db:
                by_key = db.execute(
                    f'SELECT {select_cols} FROM marketplace_settlement_imports '
                    'WHERE idempotency_key=?',
                    (clean_key,),
                ).fetchone()
                if by_key is not None:
                    if (
                        by_key[1] == plat
                        and by_key[2] == mkt
                        and by_key[3] == clean_store_ref
                        and by_key[4] == actual_sha
                        and bool(by_key[12]) == synthetic
                        and (not by_key[14] or by_key[14] == request_sha)
                    ):
                        return self._row_to_receipt(
                            by_key,
                            reused=True,
                            already_imported=True,
                            dedup_reason='idempotency_key',
                        )
                    raise ValueError('idempotency_conflict')

                by_content = db.execute(
                    f'SELECT {select_cols} FROM marketplace_settlement_imports '
                    'WHERE platform=? AND market=? AND store_ref=? '
                    'AND content_sha256=? AND synthetic=?',
                    (plat, mkt, clean_store_ref, actual_sha, int(synthetic)),
                ).fetchone()
                if by_content is not None:
                    return self._row_to_receipt(
                        by_content,
                        reused=True,
                        already_imported=True,
                        dedup_reason='content_sha256',
                    )

                if importer is not None:
                    payload = {
                        'import_id': import_id,
                        'platform': plat,
                        'market': mkt,
                        'store_ref': clean_store_ref,
                        'scope': dict(scope),
                        'synthetic': synthetic,
                        'format': detected_fmt,
                        'filename': filename,
                        'content_sha256': actual_sha,
                        'idempotency_key': clean_key,
                        'actor': clean_actor,
                        'line_count': len(entries),
                        'currencies': list(currencies),
                        'totals': copy.deepcopy(totals),
                        'settlement_lines': copy.deepcopy(entries),
                    }
                    settlement_batch_id = _extract_batch_id(importer(payload))
                elif self.settlement_reconciliation is None:
                    raise ValueError('settlement_reconciliation_unavailable')
                elif (
                    isinstance(self.settlement_reconciliation, sr_mod.SettlementReconciliation)
                    and self.settlement_reconciliation.core is self.core
                ):
                    settlement_batch_id = self._persist_into_local_settlement(
                        db,
                        scope=scope,
                        synthetic=synthetic,
                        filename=filename,
                        content_sha256=actual_sha,
                        entries=entries,
                    )
                elif hasattr(self.settlement_reconciliation, 'preview') and hasattr(
                    self.settlement_reconciliation, 'confirm'
                ):
                    settlement_batch_id = self._persist_into_duck_typed_settlement(
                        scope=scope,
                        synthetic=synthetic,
                        filename=filename,
                        entries=entries,
                        idempotency_key=clean_key,
                    )
                else:
                    raise ValueError('settlement_reconciliation_unavailable')

                imported_at = _now_iso()
                currencies_json = _encoded(currencies)
                totals_json = _encoded(totals)
                row = (
                    import_id,
                    plat,
                    mkt,
                    clean_store_ref,
                    actual_sha,
                    clean_key,
                    len(entries),
                    currencies_json,
                    totals_json,
                    settlement_batch_id,
                    clean_actor,
                    imported_at,
                    int(synthetic),
                    detected_fmt,
                    request_sha,
                )
                db.execute(
                    'INSERT INTO marketplace_settlement_imports VALUES '
                    '(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    row,
                )
                return self._row_to_receipt(
                    row,
                    reused=False,
                    already_imported=False,
                    dedup_reason=None,
                )

    def list_imports(
        self,
        platform: str | None = None,
        market: str | None = None,
        store_ref: str | None = None,
        synthetic: bool | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Read-only history of confirmed multi-platform settlement imports (no raw CSV or PII)."""
        plat: str | None = None
        if platform is not None:
            if type(platform) is not str:
                raise ValueError('unsupported_marketplace_platform')
            cand = platform.strip().lower()
            if cand not in ADAPTERS:
                raise ValueError('unsupported_marketplace_platform')
            plat = cand

        mkt: str | None = None
        if market is not None:
            if type(market) is not str:
                raise ValueError('unsupported_marketplace_market')
            cand_mkt = market.strip().upper()
            if not _MARKET_RE.fullmatch(cand_mkt):
                raise ValueError('unsupported_marketplace_market')
            if plat is not None and cand_mkt not in ADAPTERS[plat]['markets']:
                raise ValueError('unsupported_marketplace_market')
            mkt = cand_mkt

        clean_store_ref: str | None = None
        if store_ref is not None:
            clean_store_ref = _clean_text(store_ref, max_len=100, err='invalid_store_ref')

        if synthetic is not None and type(synthetic) is not bool:
            raise ValueError('invalid_synthetic_mode')

        if type(limit) is not int or not (1 <= limit <= 500):
            raise ValueError('invalid_limit')

        clauses: list[str] = []
        params: list[Any] = []
        if plat is not None:
            clauses.append('platform=?')
            params.append(plat)
        if mkt is not None:
            clauses.append('market=?')
            params.append(mkt)
        if clean_store_ref is not None:
            clauses.append('store_ref=?')
            params.append(clean_store_ref)
        if synthetic is not None:
            clauses.append('synthetic=?')
            params.append(int(synthetic))

        where_sql = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        params.append(limit + 1)

        with self.core.db() as db:
            rows = db.execute(
                'SELECT import_id, platform, market, store_ref, content_sha256, '
                'idempotency_key, line_count, currencies_json, totals_json, '
                'settlement_batch_id, actor, imported_at, synthetic, format '
                f'FROM marketplace_settlement_imports{where_sql} '
                'ORDER BY imported_at DESC, rowid DESC LIMIT ?',
                tuple(params),
            ).fetchall()

        truncated = len(rows) > limit
        items = [self._row_to_item(row) for row in rows[:limit]]
        return {
            'schema': HISTORY_SCHEMA,
            'filters': {
                'platform': plat,
                'market': mkt,
                'store_ref': clean_store_ref,
                'synthetic': synthetic,
            },
            'count': len(items),
            'truncated': truncated,
            'imports': items,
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
        """Wave 2 MCP/service tool dispatcher for confirmed settlement import & history."""
        payload = {} if args is None else args
        if type(payload) is not dict:
            raise ValueError('invalid_arguments')

        if name == 'commerce_marketplace_export_import':
            required = {
                'platform',
                'market',
                'content',
                'store_ref',
                'expected_content_sha256',
                'confirmed',
                'idempotency_key',
            }
            allowed = required | {'format', 'synthetic', 'occurred_at_fallback', 'actor'}
            if not required.issubset(payload) or set(payload) - allowed:
                raise ValueError('invalid_arguments')
            if type(payload['content']) is not str:
                raise ValueError('export_content_invalid')
            fmt_val = payload.get('format', 'auto')
            if type(fmt_val) is not str:
                raise ValueError('export_unsupported_format')
            return self.import_export(
                payload['platform'],
                payload['market'],
                payload['content'],
                store_ref=payload['store_ref'],
                expected_content_sha256=payload['expected_content_sha256'],
                confirmed=payload['confirmed'],
                idempotency_key=payload['idempotency_key'],
                fmt=fmt_val,
                actor=payload.get('actor', actor),
                synthetic=payload.get('synthetic', False),
                occurred_at_fallback=payload.get('occurred_at_fallback'),
            )

        if name == 'commerce_marketplace_export_history':
            allowed = {'platform', 'market', 'store_ref', 'synthetic', 'limit'}
            if set(payload) - allowed:
                raise ValueError('invalid_arguments')
            return self.list_imports(
                platform=payload.get('platform'),
                market=payload.get('market'),
                store_ref=payload.get('store_ref'),
                synthetic=payload.get('synthetic'),
                limit=payload.get('limit', 50),
            )

        raise ValueError('unknown_marketplace_settlement_import_tool')


def invoke(
    name: str,
    args: Mapping[str, Any] | None = None,
    *,
    importer: MarketplaceSettlementImporter,
    actor: str = 'operator',
) -> dict[str, Any]:
    """Module-level Wave 2 dispatcher delegating to a ``MarketplaceSettlementImporter``."""
    if not isinstance(importer, MarketplaceSettlementImporter):
        raise ValueError('invalid_importer')
    return importer.invoke(name, args, actor=actor)
