"""Private provider usage receipts and deterministic usage summaries.

Receipts are imported by the operator. This module never calls a model,
infers missing cost from token counts, converts currency or treats a receipt
as proof that the provider charged an account.
"""
import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import re
import time

from business_workflows.store import digest, encoded, text
from order_imports import CURRENCIES, MAX_ROWS

READ_ONLY = {
    'commerce_usage_get',
    'commerce_usage_list',
    'commerce_usage_summary',
}
REQUIRED = {
    'receipt_id',
    'provider',
    'model',
    'period_start',
    'period_end',
    'observed_at',
    'input_tokens',
    'output_tokens',
    'amount',
    'currency',
    'source_ref',
}
OPTIONAL = {'description'}
IDENTITY_SCHEMA = 'provider-mode-v2'


def _identity(entry, synthetic):
    return (synthetic, entry['provider'].casefold(), entry['receipt_id'])


def _identifier(value, code, maximum=160):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError(code)
    return value


def _date(value, code):
    if not isinstance(value, str):
        raise ValueError(code)
    try:
        if len(value) == 10:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                raise ValueError
            parsed = date.fromisoformat(value)
            return parsed.isoformat()
        if not re.match(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}', value):
            raise ValueError
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError
        return value
    except (ValueError, OverflowError):
        raise ValueError(code) from None


def _tokens(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]+', value):
        raise ValueError('usage_invalid_tokens')
    number = int(value)
    if number > 10**15:
        raise ValueError('usage_invalid_tokens')
    return number


def _amount(value):
    if value == '':
        return None
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,8})?', value):
        raise ValueError('usage_invalid_amount')
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValueError('usage_invalid_amount') from None
    if not amount.is_finite() or amount > Decimal('1000000000000'):
        raise ValueError('usage_invalid_amount')
    return format(amount, 'f')


def _entry(row, indexes, mapping):
    def cell(name):
        key = mapping.get(name, '')
        return row[indexes[key]].strip() if key and indexes[key] < len(row) else ''

    entry = {name: cell(name) for name in REQUIRED | OPTIONAL}
    for name in ('receipt_id', 'provider', 'model', 'source_ref'):
        _identifier(
            entry[name],
            'usage_invalid_' + name.upper(),
            maximum=1000 if name == 'source_ref' else 160,
        )
    period_start = _date(entry['period_start'], 'usage_invalid_period')
    period_end = _date(entry['period_end'], 'usage_invalid_period')
    if period_start[:10] > period_end[:10]:
        raise ValueError('usage_invalid_period_order')
    observed = _date(entry['observed_at'], 'usage_invalid_observed_at')
    entry.update(
        period_start=period_start,
        period_end=period_end,
        observed_at=observed,
        input_tokens=_tokens(entry['input_tokens']),
        output_tokens=_tokens(entry['output_tokens']),
        amount=_amount(entry['amount']),
        currency=entry['currency'].upper(),
    )
    if entry['currency'] not in CURRENCIES:
        raise ValueError('usage_missing_or_unsupported_currency')
    if len(entry['description']) > 1000:
        raise ValueError('usage_invalid_description')
    return entry


class UsageReceipts:
    def __init__(self, service):
        self.service, self.core = service, service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS usage_receipt_batches('
                'id TEXT PRIMARY KEY,sha256 TEXT NOT NULL,document TEXT NOT NULL,'
                'status TEXT NOT NULL,receipt TEXT,created REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS usage_receipt_lines('
                'receipt_key TEXT PRIMARY KEY,batch_id TEXT NOT NULL,'
                'document TEXT NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS usage_receipt_requests('
                'key TEXT PRIMARY KEY,sha256 TEXT NOT NULL,batch_id TEXT NOT NULL)'
            )

    def _once(self, db, key, body, make):
        text(key)
        fingerprint = digest(body)
        old = db.execute(
            'SELECT sha256,batch_id FROM usage_receipt_requests WHERE key=?',
            (key,),
        ).fetchone()
        if old:
            if old[0] != fingerprint:
                raise ValueError('usage_idempotency_conflict')
            return old[1]
        ident = make()
        db.execute(
            'INSERT INTO usage_receipt_requests VALUES (?,?,?)',
            (key, fingerprint, ident),
        )
        return ident

    def preview(
        self,
        filename,
        content,
        synthetic,
        field_mapping,
        idempotency_key,
    ):
        if type(synthetic) is not bool:
            raise ValueError('usage_invalid_mode')
        text(filename, 160)
        if not filename.lower().endswith('.csv') or '/' in filename or '\\' in filename:
            raise ValueError('usage_csv_filename_required')
        if not isinstance(content, str) or not 0 < len(content.encode('utf-8')) <= 512000:
            raise ValueError('usage_file_limit')
        if type(field_mapping) is not dict:
            raise ValueError('usage_invalid_mapping')
        if not REQUIRED <= set(field_mapping) or set(field_mapping) - REQUIRED - OPTIONAL:
            raise ValueError('usage_invalid_mapping')
        for value in field_mapping.values():
            text(value, 128)
        present = [value for value in field_mapping.values() if value]
        if len(present) != len(set(present)):
            raise ValueError('usage_invalid_mapping')
        try:
            reader = csv.reader(io.StringIO(content.removeprefix('\ufeff'), newline=''), strict=True)
            rows = []
            line_number = 1
            for row in reader:
                rows.append((line_number, row))
                line_number = reader.line_num + 1
        except (csv.Error, UnicodeError):
            raise ValueError('usage_csv_invalid') from None
        if not rows or not rows[0][1] or len(rows) - 1 > MAX_ROWS:
            raise ValueError('usage_row_limit')
        header = rows[0][1]
        if len(set(header)) != len(header) or not set(present) <= set(header):
            raise ValueError('usage_invalid_mapping')
        indexes = {name: index for index, name in enumerate(header)}
        body = {
            'filename': filename,
            'content_sha256': hashlib.sha256(content.encode('utf-8')).hexdigest(),
            'synthetic': synthetic,
            'field_mapping': field_mapping,
        }
        # The same file may have a prior preview that used global receipt IDs.
        # Keep request fingerprints stable for retries of those archived previews.
        sha = digest({**body, 'identity_schema': IDENTITY_SCHEMA})
        ident = 'usage_' + sha[:24]
        with self.core.atomic() as db:
            def make():
                entries, row_numbers, errors = [], [], []
                grouped = {}
                for row_number, row in rows[1:]:
                    try:
                        if len(row) != len(header):
                            raise ValueError('usage_column_count_mismatch')
                        entry = _entry(row, indexes, field_mapping)
                    except ValueError as exc:
                        errors.append({'row': row_number, 'code': str(exc)})
                        continue
                    grouped.setdefault(_identity(entry, synthetic), []).append(
                        (row_number, entry)
                    )
                duplicates = 0
                for same_id in grouped.values():
                    if len({encoded(item[1]) for item in same_id}) > 1:
                        errors.extend(
                            {
                                'row': row_number,
                                'code': 'usage_receipt_identity_conflict',
                            }
                            for row_number, _ in same_id
                        )
                    else:
                        row_number, entry = same_id[0]
                        entries.append(entry)
                        row_numbers.append(row_number)
                        duplicates += len(same_id) - 1
                document = {
                    **body,
                    'identity_schema': IDENTITY_SCHEMA,
                    'row_count': len(rows) - 1,
                    'valid': entries,
                    'row_numbers': row_numbers,
                    'errors': sorted(errors, key=lambda item: item['row']),
                    'preview_duplicates': duplicates,
                }
                db.execute(
                    'INSERT OR IGNORE INTO usage_receipt_batches '
                    'VALUES (?,?,?,?,NULL,?)',
                    (ident, sha, encoded(document), 'preview', time.time()),
                )
                return ident

            result = self._once(
                db,
                idempotency_key,
                {'action': 'preview', **body},
                make,
            )
        return self.get(result)

    def _load(self, ident):
        text(ident)
        with self.core.db() as db:
            row = db.execute(
                'SELECT * FROM usage_receipt_batches WHERE id=?',
                (ident,),
            ).fetchone()
        if row is None:
            raise ValueError('usage_batch_not_found')
        return row, json.loads(row[2])

    def get(self, batch_id):
        row, document = self._load(batch_id)
        receipt = json.loads(row[4]) if row[4] else {}
        lines = document.get('row_numbers', [])
        return {
            'id': row[0],
            'sha256': row[1],
            'status': row[3],
            **{
                key: document[key]
                for key in ('synthetic', 'filename', 'row_count', 'content_sha256')
            },
            'valid_count': len(document['valid']),
            'quarantined_count': len(document['errors']),
            'preview': [
                {**entry, 'row_number': lines[index] if index < len(lines) else None}
                for index, entry in enumerate(document['valid'][:50])
            ],
            'quarantined': document['errors'][:50],
            'preview_truncated': len(document['valid']) > 50
            or len(document['errors']) > 50,
            'accepted_count': 0,
            'duplicate_count': document['preview_duplicates'],
            **receipt,
            'data_source': 'operator_usage_csv_import_unverified',
            'cost_inferred_from_tokens': False,
            'currency_conversion': False,
            'external_execution_allowed': False,
        }

    def listing(self, synthetic):
        if type(synthetic) is not bool:
            raise ValueError('usage_invalid_mode')
        with self.core.db() as db:
            ids = [
                row[0]
                for row in db.execute(
                    "SELECT id FROM usage_receipt_batches "
                    "WHERE json_extract(document, '$.synthetic')=? "
                    "ORDER BY created DESC LIMIT 501",
                    (synthetic,),
                )
            ]
        items = [self.get(ident) for ident in ids]
        return {
            'items': [
                {
                    key: value
                    for key, value in item.items()
                    if key not in ('preview', 'quarantined')
                }
                for item in items
            ][:500],
            'truncated': len(ids) > 500,
            'notice': '本机用量资料未与供应商账单自动核对；费用未知不按 Token 推算。',
        }

    def confirm(self, batch_id, expected_sha256, confirmed, idempotency_key):
        if confirmed is not True:
            raise ValueError('usage_explicit_confirmation_required')
        with self.core.atomic() as db:
            def make():
                row, document = self._load(batch_id)
                if row[1] != expected_sha256:
                    raise ValueError('usage_source_changed')
                if row[3] != 'preview':
                    return batch_id
                accepted = duplicates = 0
                errors = list(document['errors'])
                row_numbers = document.get('row_numbers', [])
                for index, entry in enumerate(document['valid']):
                    identity = _identity(entry, document['synthetic'])
                    receipt_key = digest([IDENTITY_SCHEMA, *identity])
                    old_entries = db.execute(
                        'SELECT l.document, json_extract(b.document, \'$.synthetic\') '
                        'FROM usage_receipt_lines l JOIN usage_receipt_batches b ON l.batch_id=b.id '
                        'WHERE l.receipt_key IN (?,?)',
                        (receipt_key, digest(entry['receipt_id'])),
                    )
                    old = None
                    for original, synthetic in old_entries:
                        previous = json.loads(original)
                        if _identity(previous, bool(synthetic)) == identity:
                            old = previous
                            break
                    if old is not None:
                        if old == entry:
                            duplicates += 1
                        else:
                            errors.append(
                                {
                                    'row': row_numbers[index] if index < len(row_numbers) else 0,
                                    'code': 'usage_existing_receipt_conflict',
                                }
                            )
                        continue
                    db.execute(
                        'INSERT INTO usage_receipt_lines VALUES (?,?,?)',
                        (receipt_key, batch_id, encoded(entry)),
                    )
                    accepted += 1
                receipt = {
                    'accepted_count': accepted,
                    'duplicate_count': document['preview_duplicates']
                    + duplicates,
                    'quarantined_count': len(errors),
                    'quarantined': sorted(errors, key=lambda item: item['row'])[:50],
                    'preview_truncated': len(document['valid']) > 50
                    or len(errors) > 50,
                }
                status = (
                    'partial'
                    if errors and accepted
                    else 'rejected'
                    if errors and not accepted
                    else 'confirmed'
                )
                db.execute(
                    'UPDATE usage_receipt_batches SET status=?,receipt=? WHERE id=?',
                    (status, encoded(receipt), batch_id),
                )
                return batch_id

            ident = self._once(
                db,
                idempotency_key,
                {'action': 'confirm', 'id': batch_id, 'sha256': expected_sha256},
                make,
            )
        return self.get(ident)

    def invoke(self, name, args):
        action = name.removeprefix('commerce_usage_')
        if action == 'summary':
            return self.summary_with_batch_modes(**args)
        return {
            'preview': self.preview,
            'get': self.get,
            'list': self.listing,
            'confirm': self.confirm,
        }[action](**args)

    def summary_with_batch_modes(self, **args):
        if type(args.get('synthetic')) is not bool:
            raise ValueError('usage_invalid_mode')
        with self.core.db() as db:
            original = self._entries_with_modes(db, args['synthetic'])
        return self._summarize_entries(original, **args)

    @staticmethod
    def _entries_with_modes(db, synthetic):
        rows = db.execute(
            'SELECT l.document FROM usage_receipt_lines l '
            'JOIN usage_receipt_batches b ON b.id=l.batch_id '
            "WHERE json_extract(b.document, '$.synthetic')=? ORDER BY l.rowid",
            (synthetic,),
        )
        return [json.loads(line) for (line,) in rows]

    def _summarize_entries(
        self,
        entries,
        synthetic,
        provider='',
        model='',
        period_start='',
        period_end='',
    ):
        if type(synthetic) is not bool:
            raise ValueError('usage_invalid_mode')
        for value in (provider, model):
            if not isinstance(value, str) or len(value) > 160 or any(
                ord(char) < 32 for char in value
            ):
                raise ValueError('usage_invalid_filter')
        for value in (period_start, period_end):
            if value:
                _date(value, 'usage_invalid_filter')
        if period_start and period_end and period_start[:10] > period_end[:10]:
            raise ValueError('usage_invalid_period_order')
        filtered = []
        for entry in entries:
            if provider and provider.casefold() not in entry['provider'].casefold():
                continue
            if model and model.casefold() not in entry['model'].casefold():
                continue
            observed = entry['observed_at'][:10]
            if period_start and observed < period_start[:10]:
                continue
            if period_end and observed > period_end[:10]:
                continue
            filtered.append(entry)
        groups = {}
        for entry in filtered:
            key = (entry['provider'], entry['model'], entry['currency'])
            bucket = groups.setdefault(
                key,
                {
                    'input_tokens': 0,
                    'output_tokens': 0,
                    'known_cost': Decimal(0),
                    'known_cost_receipts': 0,
                    'unknown_cost_receipts': 0,
                    'receipts': 0,
                },
            )
            bucket['input_tokens'] += entry['input_tokens']
            bucket['output_tokens'] += entry['output_tokens']
            bucket['receipts'] += 1
            if entry['amount'] is None:
                bucket['unknown_cost_receipts'] += 1
            else:
                bucket['known_cost'] += Decimal(entry['amount'])
                bucket['known_cost_receipts'] += 1
        items = [
            {
                'provider': provider_name,
                'model': model_name,
                'currency': currency,
                'receipts': bucket['receipts'],
                'input_tokens': bucket['input_tokens'],
                'output_tokens': bucket['output_tokens'],
                'total_tokens': bucket['input_tokens'] + bucket['output_tokens'],
                'known_cost': format(bucket['known_cost'], 'f') if bucket['known_cost_receipts'] else None,
                'known_cost_receipts': bucket['known_cost_receipts'],
                'unknown_cost_receipts': bucket['unknown_cost_receipts'],
            }
            for (provider_name, model_name, currency), bucket in sorted(groups.items())
        ]
        return {
            'schema': 'commerce-usage-summary-v1',
            'synthetic': synthetic,
            'filters': {
                'provider': provider,
                'model': model,
                'period_start': period_start,
                'period_end': period_end,
            },
            'items': items,
            'receipt_count': len(filtered),
            'unknown_cost_receipts': sum(
                item['unknown_cost_receipts'] for item in items
            ),
            'cost_inferred_from_tokens': False,
            'currency_conversion': False,
            'data_source': 'operator_usage_csv_import_unverified',
            'notice': '费用只汇总账单中明确提供的金额；Token 数量不能推定金额。',
        }


def definitions(schema, string):
    return [
        (
            'commerce_usage_preview',
            '预览本机模型用量CSV，隔离无效Token、金额、日期、币种和重复回执；不调用模型或供应商。',
            schema(
                {
                    'filename': string,
                    'content': {
                        'type': 'string',
                        'minLength': 1,
                        'maxLength': 512000,
                    },
                    'synthetic': {'type': 'boolean'},
                    'field_mapping': {'type': 'object'},
                    'idempotency_key': string,
                },
                [
                    'filename',
                    'content',
                    'synthetic',
                    'field_mapping',
                    'idempotency_key',
                ],
            ),
        ),
        (
            'commerce_usage_get',
            '读取用量CSV预览、确认回执与隔离原因；不代表供应商账单已核实。',
            schema({'batch_id': string}, ['batch_id']),
        ),
        (
            'commerce_usage_list',
            '读取本机模型用量批次；不读取供应商账户。',
            schema({'synthetic': {'type': 'boolean'}}, ['synthetic']),
        ),
        (
            'commerce_usage_confirm',
            '明确确认准确哈希的本机用量导入；原子去重，不调用模型或供应商。',
            schema(
                {
                    'batch_id': string,
                    'expected_sha256': string,
                    'confirmed': {'type': 'boolean'},
                    'idempotency_key': string,
                },
                [
                    'batch_id',
                    'expected_sha256',
                    'confirmed',
                    'idempotency_key',
                ],
            ),
        ),
        (
            'commerce_usage_summary',
            '按供应商、模型、币种和观察日期汇总用量；未知金额单独保留，不按Token推算费用。',
            schema(
                {
                    'synthetic': {'type': 'boolean'},
                    'provider': {'type': 'string', 'maxLength': 160},
                    'model': {'type': 'string', 'maxLength': 160},
                    'period_start': {'type': 'string', 'maxLength': 40},
                    'period_end': {'type': 'string', 'maxLength': 40},
                },
                ['synthetic'],
            ),
        ),
    ]
