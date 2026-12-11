"""Private settlement intake and order-level reconciliation.

The module accepts an operator CSV as evidence, never platform writes and never
currency conversion. Imported orders and settlement entries only reconcile when
their platform/store/market scope and synthetic mode match exactly.
"""
import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import re
import time

from business_workflows.store import digest, encoded, text
from commerce_core import PLATFORMS
from order_imports import CURRENCIES, MAX_ROWS

READ_ONLY = {
    'commerce_settlement_get',
    'commerce_settlement_list',
    'commerce_settlement_reconcile',
    'commerce_settlement_export',
}

REQUIRED = {
    'entry_id',
    'order_id',
    'line_id',
    'category',
    'occurred_at',
    'amount',
    'currency',
}
OPTIONAL = {'description', 'document_ref', 'settlement_ref'}
CATEGORIES = {
    'sale',
    'discount',
    'commission',
    'fulfillment',
    'refund',
    'return',
    'advertising',
    'purchase',
    'inbound_shipping',
    'payout',
    'platform_accrual',
    'adjustment',
}
CASH = {'payout'}
ACCRUAL = 'platform_accrual'
REQUIRED_CONTRIBUTION = {
    'sale',
    'commission',
    'fulfillment',
    'purchase',
    'inbound_shipping',
    'advertising',
}
PLATFORM_NET = {'sale', 'discount', 'commission', 'fulfillment', 'refund', 'return', 'adjustment'}
DRILL_CENTS = Decimal('0.01')
REPORT_FIELDS = ('id', 'batch_id', 'version', 'basis_sha256', 'status', 'saved_at', 'sha256')
REPORT_COLUMNS = ','.join(REPORT_FIELDS)


def _scope(value):
    if type(value) is not dict or set(value) != {'platform', 'store_ref', 'market'}:
        raise ValueError('settlement_invalid_scope')
    if value['platform'] not in (*PLATFORMS, 'local'):
        raise ValueError('settlement_invalid_platform')
    for item in value.values():
        text(item, 100)
        if any(ord(char) < 32 for char in item):
            raise ValueError('settlement_invalid_scope')
    if not re.fullmatch('[A-Z]{2}', value['market']):
        raise ValueError('settlement_invalid_market')


def _money(raw):
    if not isinstance(raw, str) or not re.fullmatch(r'-?[0-9]+(?:\.[0-9]{1,8})?', raw):
        raise ValueError('settlement_invalid_amount')
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        raise ValueError('settlement_invalid_amount') from None
    if not amount.is_finite() or abs(amount) > Decimal('1000000000000'):
        raise ValueError('settlement_invalid_amount')
    return format(amount, 'f')


def _time(raw):
    if not isinstance(raw, str):
        raise ValueError('settlement_invalid_occurred_at')
    try:
        if len(raw) == 10:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw):
                raise ValueError
            date.fromisoformat(raw)
        else:
            if not re.match(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}', raw):
                raise ValueError
            value = datetime.fromisoformat(raw.replace('Z', '+00:00'))
            if value.tzinfo is None:
                raise ValueError
    except (ValueError, OverflowError):
        raise ValueError('settlement_invalid_occurred_at') from None
    return raw


def _entry(row, indexes, mapping):
    def cell(name):
        key = mapping.get(name, '')
        return row[indexes[key]].strip() if key and indexes[key] < len(row) else ''

    entry = {name: cell(name) for name in REQUIRED | OPTIONAL}
    for key in ('entry_id', 'category'):
        value = entry[key]
        if not value or len(value) > 128 or any(ord(char) < 32 for char in value):
            raise ValueError('settlement_invalid_' + key.upper())
    for key in ('order_id', 'line_id'):
        value = entry[key]
        if len(value) > 128 or any(ord(char) < 32 for char in value):
            raise ValueError('settlement_invalid_' + key.upper())
    if bool(entry['order_id']) != bool(entry['line_id']):
        raise ValueError('settlement_order_line_pair_required')
    if entry['category'] not in CATEGORIES:
        raise ValueError('settlement_invalid_category')
    entry['occurred_at'] = _time(entry['occurred_at'])
    entry['amount'] = _money(entry['amount'])
    entry['currency'] = entry['currency'].upper()
    if entry['currency'] not in CURRENCIES:
        raise ValueError('settlement_missing_or_unsupported_currency')
    for key in OPTIONAL:
        if len(entry[key]) > 1000 or any(ord(char) < 32 and char not in '\t\n\r' for char in entry[key]):
            raise ValueError('settlement_invalid_' + key.upper())
    if entry['category'] == ACCRUAL and (not entry['order_id'] or not entry['document_ref']):
        raise ValueError('settlement_accrual_order_and_document_required')
    if entry['settlement_ref']:
        if (entry['category'] not in PLATFORM_NET | CASH or not entry['document_ref']
                or len(entry['settlement_ref']) > 128 or any(ord(char) < 32 for char in entry['settlement_ref'])):
            raise ValueError('settlement_invalid_settlement_ref')
    else:
        # Unmapped optional fields leave old entry identities unchanged.
        del entry['settlement_ref']
    return entry


def _entry_reference(entry):
    return {key: entry[key] for key in (
        'entry_id', 'order_id', 'line_id', 'category', 'occurred_at', 'amount',
        'currency', 'document_ref', 'batch_id', 'batch_sha256',
        'settlement_ref', 'settlement_ref_batch_id', 'settlement_ref_batch_sha256',
    ) if key in entry}


def _accrual_reports(groups):
    return [
        {
            'order_id': key[0], 'line_id': key[1], 'currency': key[2], 'document_ref': key[3],
            'amount': format(sum((Decimal(entry['amount']) for entry in rows), Decimal(0)), 'f'),
            'occurred_dates': sorted({entry['occurred_at'][:10] for entry in rows}),
            'entries': [_entry_reference(entry) for entry in rows],
        }
        for key, rows in sorted(groups.items())
    ]


def _cash_group(entry):
    if entry.get('settlement_ref'):
        return entry['currency'], 'period', entry['settlement_ref'], ''
    if entry['order_id']:
        return entry['currency'], 'order_line', entry['order_id'], entry['line_id']
    return None


def _cash_reports(platform_entries, payouts):
    net_by_group = {}
    paid_by_group = {}
    for entry in platform_entries:
        net_by_group.setdefault(_cash_group(entry), []).append(entry)
    for entry in payouts:
        group = _cash_group(entry)
        if group:
            paid_by_group.setdefault(group, []).append(entry)
    results = []
    for group in sorted(net_by_group.keys() | paid_by_group.keys()):
        currency, kind, reference, line_id = group
        net_entries = net_by_group.get(group, [])
        payout_entries = paid_by_group.get(group, [])
        net = sum((Decimal(item['amount']) for item in net_entries), Decimal(0)) if net_entries else None
        paid = sum((Decimal(item['amount']) for item in payout_entries), Decimal(0)) if payout_entries else None
        variance = paid - net if paid is not None and net is not None else None
        results.append({
            'currency': currency,
            'basis': kind,
            'settlement_ref': reference if kind == 'period' else None,
            'order_id': reference if kind == 'order_line' else None,
            'line_id': line_id if kind == 'order_line' else None,
            'platform_net': format(net, 'f') if net is not None else None,
            'payout_total': format(paid, 'f') if paid is not None else None,
            'variance': format(variance, 'f') if variance is not None else None,
            'platform_entries': [_entry_reference(entry) for entry in net_entries],
            'payout_entries': [_entry_reference(entry) for entry in payout_entries],
        })
    return results


class SettlementReconciliation:
    def __init__(self, service):
        self.service, self.core = service, service.core
        with self.core.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS settlement_batches('
                'id TEXT PRIMARY KEY,sha256 TEXT NOT NULL,document TEXT NOT NULL,'
                'status TEXT NOT NULL,receipt TEXT,created REAL NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS settlement_lines('
                'scope_key TEXT NOT NULL,entry_key TEXT NOT NULL,batch_id TEXT NOT NULL,'
                'document TEXT NOT NULL,PRIMARY KEY(scope_key,entry_key))'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS settlement_line_allocations('
                'scope_key TEXT NOT NULL,entry_key TEXT NOT NULL,batch_id TEXT NOT NULL,'
                'settlement_ref TEXT NOT NULL,PRIMARY KEY(scope_key,entry_key))'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS settlement_requests('
                'key TEXT PRIMARY KEY,sha256 TEXT NOT NULL,batch_id TEXT NOT NULL)'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS settlement_reports('
                'id TEXT PRIMARY KEY,batch_id TEXT NOT NULL,version INTEGER NOT NULL,basis_sha256 TEXT NOT NULL,'
                'status TEXT NOT NULL,saved_at TEXT NOT NULL,sha256 TEXT NOT NULL,content TEXT NOT NULL,'
                'UNIQUE(batch_id,version),UNIQUE(batch_id,basis_sha256))'
            )

    def _once(self, db, key, body, make):
        text(key)
        fingerprint = digest(body)
        old = db.execute(
            'SELECT sha256,batch_id FROM settlement_requests WHERE key=?',
            (key,),
        ).fetchone()
        if old:
            if old[0] != fingerprint:
                raise ValueError('settlement_idempotency_conflict')
            return old[1]
        ident = make()
        db.execute(
            'INSERT INTO settlement_requests VALUES (?,?,?)',
            (key, fingerprint, ident),
        )
        return ident

    def preview(
        self,
        filename,
        content,
        scope,
        synthetic,
        field_mapping,
        idempotency_key,
    ):
        if type(synthetic) is not bool:
            raise ValueError('settlement_invalid_mode')
        _scope(scope)
        text(filename, 160)
        if not filename.lower().endswith('.csv') or '/' in filename or '\\' in filename:
            raise ValueError('settlement_csv_filename_required')
        if not isinstance(content, str) or not 0 < len(content.encode('utf-8')) <= 512000:
            raise ValueError('settlement_file_limit')
        if type(field_mapping) is not dict:
            raise ValueError('settlement_invalid_mapping')
        if not REQUIRED <= set(field_mapping) or set(field_mapping) - REQUIRED - OPTIONAL:
            raise ValueError('settlement_invalid_mapping')
        for value in field_mapping.values():
            text(value, 128)
        present = [value for value in field_mapping.values() if value]
        if len(present) != len(set(present)):
            raise ValueError('settlement_invalid_mapping')
        try:
            rows = list(
                csv.reader(io.StringIO(content.removeprefix('\ufeff'), newline=''), strict=True)
            )
        except (csv.Error, UnicodeError):
            raise ValueError('settlement_csv_invalid') from None
        if not rows or not rows[0] or len(rows) - 1 > MAX_ROWS:
            raise ValueError('settlement_row_limit')
        header = rows[0]
        if len(set(header)) != len(header) or not set(present) <= set(header):
            raise ValueError('settlement_invalid_mapping')
        indexes = {name: index for index, name in enumerate(header)}
        body = {
            'filename': filename,
            'content_sha256': hashlib.sha256(content.encode('utf-8')).hexdigest(),
            'scope': scope,
            'synthetic': synthetic,
            'field_mapping': field_mapping,
        }
        sha = digest(body)
        ident = 'settlement_' + sha[:24]
        with self.core.atomic() as db:
            def make():
                entries, errors = [], []
                grouped = {}
                for row_number, row in enumerate(rows[1:], 2):
                    try:
                        if len(row) != len(header):
                            raise ValueError('settlement_column_count_mismatch')
                        entry = _entry(row, indexes, field_mapping)
                    except ValueError as exc:
                        errors.append({'row': row_number, 'code': str(exc)})
                        continue
                    grouped.setdefault(entry['entry_id'], []).append((row_number, entry))
                duplicates = 0
                for same_id in grouped.values():
                    if len({encoded(item[1]) for item in same_id}) > 1:
                        errors.extend(
                            {
                                'row': row_number,
                                'code': 'settlement_entry_identity_conflict',
                            }
                            for row_number, _ in same_id
                        )
                    else:
                        entries.append(same_id[0][1])
                        duplicates += len(same_id) - 1
                document = {
                    **body,
                    'row_count': len(rows) - 1,
                    'valid': entries,
                    'errors': sorted(errors, key=lambda item: item['row']),
                    'preview_duplicates': duplicates,
                }
                db.execute(
                    'INSERT OR IGNORE INTO settlement_batches '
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
                'SELECT * FROM settlement_batches WHERE id=?',
                (ident,),
            ).fetchone()
        if row is None:
            raise ValueError('settlement_batch_not_found')
        return row, json.loads(row[2])

    def get(self, batch_id, *, include_report_versions=True):
        row, document = self._load(batch_id)
        receipt = json.loads(row[4]) if row[4] else {}
        result = {
            'id': row[0],
            'sha256': row[1],
            'status': row[3],
            **{
                key: document[key]
                for key in (
                    'scope',
                    'synthetic',
                    'filename',
                    'row_count',
                    'content_sha256',
                )
            },
            'valid_count': len(document['valid']),
            'quarantined_count': len(document['errors']),
            'preview': document['valid'][:50],
            'quarantined': document['errors'][:50],
            'preview_truncated': len(document['valid']) > 50
            or len(document['errors']) > 50,
            'accepted_count': 0,
            'duplicate_count': document['preview_duplicates'],
            **receipt,
            'data_source': 'operator_settlement_csv_import_unverified',
            'currency_conversion': False,
            'external_execution_allowed': False,
        }
        if include_report_versions:
            with self.core.db() as db:
                result['report_versions'] = [
                    dict(zip(REPORT_FIELDS, version)) for version in db.execute(
                        f'SELECT {REPORT_COLUMNS} FROM settlement_reports WHERE batch_id=? ORDER BY version DESC',
                        (batch_id,),
                    )
                ]
        return result

    def listing(self, synthetic):
        if type(synthetic) is not bool:
            raise ValueError('settlement_invalid_mode')
        with self.core.db() as db:
            ids = [
                row[0]
                for row in db.execute(
                    "SELECT id FROM settlement_batches "
                    "WHERE json_extract(document, '$.synthetic')=? "
                    "ORDER BY created DESC LIMIT 501",
                    (synthetic,),
                )
            ]
        items = [self.get(ident, include_report_versions=False) for ident in ids]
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
            'notice': '本机导入结算资料未独立核实；回款和费用以原始账单为准。',
        }

    def confirm(self, batch_id, expected_sha256, confirmed, idempotency_key):
        if confirmed is not True:
            raise ValueError('settlement_explicit_confirmation_required')
        with self.core.atomic() as db:
            def make():
                row, document = self._load(batch_id)
                if row[1] != expected_sha256:
                    raise ValueError('settlement_source_changed')
                if row[3] != 'preview':
                    return batch_id
                scope_key = digest([document['scope'], document['synthetic']])
                accepted = duplicates = 0
                errors = list(document['errors'])
                for entry in document['valid']:
                    entry_key = digest(entry['entry_id'])
                    old = db.execute(
                        'SELECT l.document,a.settlement_ref FROM settlement_lines l '
                        'LEFT JOIN settlement_line_allocations a USING (scope_key,entry_key) '
                        'WHERE l.scope_key=? AND l.entry_key=?',
                        (scope_key, entry_key),
                    ).fetchone()
                    if old:
                        recorded = json.loads(old[0])
                        if recorded == entry or (old[1] and {**recorded, 'settlement_ref': old[1]} == entry):
                            duplicates += 1
                        elif (not old[1] and 'settlement_ref' not in recorded and entry.get('settlement_ref')
                              and recorded == {key: value for key, value in entry.items() if key != 'settlement_ref'}):
                            db.execute(
                                'INSERT INTO settlement_line_allocations VALUES (?,?,?,?)',
                                (scope_key, entry_key, batch_id, entry['settlement_ref']),
                            )
                            accepted += 1
                        else:
                            errors.append(
                                {
                                    'row': 0,
                                    'code': 'settlement_existing_entry_conflict',
                                }
                            )
                        continue
                    db.execute(
                        'INSERT INTO settlement_lines VALUES (?,?,?,?)',
                        (scope_key, entry_key, batch_id, encoded(entry)),
                    )
                    accepted += 1
                receipt = {
                    'accepted_count': accepted,
                    'duplicate_count': document['preview_duplicates']
                    + duplicates,
                    'quarantined_count': len(errors),
                    'quarantined': errors[:50],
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
                    'UPDATE settlement_batches SET status=?,receipt=? WHERE id=?',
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

    @staticmethod
    def _amount(entry):
        return Decimal(entry['amount'])

    def reconcile(self, batch_id, report_id=None):
        if report_id is not None:
            _, content = self._saved_report(batch_id, report_id)
            return json.loads(content)['reconciliation']
        row, document = self._load(batch_id)
        if row[3] == 'preview':
            raise ValueError('settlement_batch_not_confirmed')
        scope, synthetic = document['scope'], document['synthetic']
        scope_key = digest([scope, synthetic])
        with self.core.db() as db:
            if not db.in_transaction:
                db.execute('BEGIN')
            entries = []
            for raw, source_id, source_sha, ref, ref_id, ref_sha in db.execute(
                    'SELECT l.document,l.batch_id,b.sha256,a.settlement_ref,a.batch_id,ab.sha256 '
                    'FROM settlement_lines l '
                    'JOIN settlement_batches b ON b.id=l.batch_id '
                    'LEFT JOIN settlement_line_allocations a USING (scope_key,entry_key) '
                    'LEFT JOIN settlement_batches ab ON ab.id=a.batch_id '
                    'WHERE l.scope_key=? ORDER BY l.rowid',
                    (scope_key,),
            ):
                entry = dict(json.loads(raw), batch_id=source_id, batch_sha256=source_sha)
                if ref:
                    entry.update(settlement_ref=ref, settlement_ref_batch_id=ref_id, settlement_ref_batch_sha256=ref_sha)
                entries.append(entry)
            orders = []
            order_evidence = []
            for raw, batch_id_, batch_sha in db.execute(
                'SELECT l.document,b.id,b.sha256 FROM order_import_lines l '
                'JOIN order_import_batches b ON b.id=l.batch_id '
                "WHERE b.status IN ('confirmed','partial') "
                "AND json_extract(b.document, '$.synthetic')=? "
                "AND json_extract(b.document, '$.scope.platform')=? "
                "AND json_extract(b.document, '$.scope.store_ref')=? "
                "AND json_extract(b.document, '$.scope.market')=? ORDER BY l.rowid",
                (synthetic, scope['platform'], scope['store_ref'], scope['market']),
            ):
                order = json.loads(raw)
                orders.append(order)
                order_evidence.append({
                    'order_id': order['order_id'], 'line_id': order['line_id'],
                    'order_date': order['order_date'], 'line_sha256': digest(order),
                    'batch_id': batch_id_, 'batch_sha256': batch_sha,
                })
            # Bridge live-synced Ozon orders (when financial_data price/currency is present)
            # into settlement reconciliation without requiring manual CSV order re-import.
            if scope['platform'] == 'ozon' and not synthetic and getattr(self.service, 'live', None) is not None:
                live_cfg = self.service.live.config()
                conn_id = live_cfg.get('connection_id', '')
                if conn_id and scope['store_ref'] in ('ozon-live', conn_id) and scope['market'] == 'RU':
                    live_snap = self.service.live.snapshot(conn_id, 'orders')
                    if live_snap:
                        existing_keys = {(o['order_id'], o['line_id']) for o in orders}
                        for rec in (live_snap.get('data') or {}).get('records') or []:
                            posting = rec.get('posting_number')
                            order_date = (rec.get('created_at') or '')[:10]
                            for prod in rec.get('products') or []:
                                line_id = prod.get('offer_id') or prod.get('sku')
                                price_val = prod.get('price')
                                curr_val = prod.get('currency_code')
                                qty_val = prod.get('quantity')
                                if not (posting and line_id and price_val and curr_val and qty_val):
                                    continue
                                if (posting, line_id) in existing_keys:
                                    continue
                                live_order = {
                                    'order_id': posting,
                                    'line_id': line_id,
                                    'sku': line_id,
                                    'quantity': qty_val,
                                    'unit_price': str(price_val),
                                    'currency': curr_val,
                                    'order_date': order_date,
                                }
                                orders.append(live_order)
                                existing_keys.add((posting, line_id))
                                order_evidence.append({
                                    'order_id': posting, 'line_id': line_id,
                                    'order_date': order_date, 'line_sha256': digest(live_order),
                                    'batch_id': 'live_snapshot:' + live_snap['id'],
                                    'batch_sha256': live_snap['sha256'],
                                })

        by_order = {}
        unmatched_entries = []
        for order in orders:
            by_order.setdefault((order['order_id'], order['line_id']), []).append(order)
        grouped = {}
        accruals = {}
        payouts = []
        for entry in entries:
            key = (entry['order_id'], entry['line_id'])
            if entry['category'] in CASH:
                if not entry['order_id'] or (key in by_order and {o['currency'] for o in by_order[key]} == {entry['currency']}):
                    payouts.append(entry)
                else:
                    unmatched_entries.append(entry)
            elif key not in by_order:
                unmatched_entries.append(entry)
            elif entry['category'] == ACCRUAL:
                report = (*key, entry['currency'], entry['document_ref'])
                accruals.setdefault(report, []).append(entry)
            else:
                grouped.setdefault(key, []).append(entry)

        result_orders = []
        platform_entries = []
        for key, order_rows in by_order.items():
            if len({encoded(item) for item in order_rows}) > 1:
                result_orders.append(
                    {
                        'order_id': key[0],
                        'line_id': key[1],
                        'status': 'conflicting_order_rows',
                        'details': '同一订单行存在多份不同订单资料，需先核对。',
                    }
                )
                continue
            order = order_rows[0]
            lines = grouped.get(key, [])
            if not lines:
                result_orders.append(
                    {
                        'order_id': key[0],
                        'line_id': key[1],
                        'sku': order['sku'],
                        'currency': order['currency'],
                        'expected_gross_sales': format(
                            Decimal(order['unit_price']) * order['quantity'],
                            'f',
                        ),
                        'actual_contribution': None,
                        'status': 'missing_settlement',
                        'missing_categories': sorted(REQUIRED_CONTRIBUTION),
                    }
                )
                continue
            currencies = {entry['currency'] for entry in lines} | {order['currency']}
            if len(currencies) != 1:
                result_orders.append(
                    {
                        'order_id': key[0],
                        'line_id': key[1],
                        'sku': order['sku'],
                        'status': 'currency_mismatch',
                        'currency': order['currency'],
                        'expected_gross_sales': format(Decimal(order['unit_price']) * order['quantity'], 'f'),
                        'actual_contribution': None,
                        'currencies': sorted(currencies),
                        'recorded_entries': [_entry_reference(entry) for entry in lines],
                    }
                )
                continue
            currency = currencies.pop()
            categories = {entry['category'] for entry in lines}
            platform_lines = [entry for entry in lines if entry['category'] in PLATFORM_NET]
            platform_entries.extend(platform_lines)
            expected = Decimal(order['unit_price']) * order['quantity']
            sale = sum(
                (
                    self._amount(entry)
                    for entry in lines
                    if entry['category'] == 'sale'
                ),
                Decimal(0),
            )
            platform_net = sum((self._amount(entry) for entry in platform_lines), Decimal(0))
            contribution = sum((self._amount(entry) for entry in lines), Decimal(0))
            missing = sorted(
                category for category in REQUIRED_CONTRIBUTION if category not in categories
            )
            gross_match = 'sale' in categories and abs(sale - expected) <= DRILL_CENTS
            reconciled = gross_match and not missing
            result_orders.append(
                {
                    'order_id': key[0],
                    'line_id': key[1],
                    'sku': order['sku'],
                    'quantity': order['quantity'],
                    'currency': currency,
                    'expected_gross_sales': format(expected, 'f'),
                    'recorded_sale': format(sale, 'f') if 'sale' in categories else None,
                    'sale_difference': format(sale - expected, 'f') if 'sale' in categories else None,
                    'platform_net': format(platform_net, 'f') if categories & PLATFORM_NET else None,
                    'platform_evidence_complete': gross_match and {'commission', 'fulfillment'} <= categories,
                    'recorded_subtotal': format(contribution, 'f'),
                    'actual_contribution': format(contribution, 'f') if reconciled else None,
                    'recorded_entries': [_entry_reference(entry) for entry in lines],
                    'matched_categories': sorted(categories),
                    'missing_categories': missing,
                    'gross_match': gross_match,
                    'status': 'reconciled' if reconciled else 'needs_evidence',
                }
            )

        unmatched = [_entry_reference(entry) for entry in unmatched_entries]

        contributions = {}
        for item in result_orders:
            if not item.get('currency'):
                continue
            bucket = contributions.setdefault(item['currency'], {})
            for amount in ('actual_contribution', 'platform_net'):
                if item.get(amount) is not None:
                    bucket[amount] = bucket.get(amount, Decimal(0)) + Decimal(item[amount])
            bucket['order_lines'] = bucket.get('order_lines', 0) + 1
        for entry in unmatched_entries:
            if entry['category'] not in CASH and entry['category'] != ACCRUAL:
                bucket = contributions.setdefault(entry['currency'], {})
                bucket['unallocated_contribution'] = bucket.get('unallocated_contribution', Decimal(0)) + self._amount(entry)

        payouts_by_currency = {}
        unallocated_payouts = []
        for payout in payouts:
            payouts_by_currency[payout['currency']] = payouts_by_currency.get(
                payout['currency'], Decimal(0)
            ) + self._amount(payout)
            if not _cash_group(payout):
                unallocated_payouts.append(
                    {
                        key: payout[key]
                        for key in (
                            'entry_id',
                            'occurred_at',
                            'amount',
                            'currency',
                            'document_ref',
                        )
                    }
                )

        cash_allocations = _cash_reports(platform_entries, payouts)
        cash_by_currency = {}
        for item in cash_allocations:
            cash_by_currency.setdefault(item['currency'], []).append(item)
        unallocated_currencies = {item['currency'] for item in unallocated_payouts}
        currencies = sorted(set(contributions) | set(payouts_by_currency))
        platform_evidence_complete = (bool(result_orders) and all(item.get('platform_evidence_complete') for item in result_orders)
                                      and not any(entry['category'] in PLATFORM_NET for entry in unmatched_entries))
        summary = []
        for currency in currencies:
            bucket = contributions.get(currency, {})
            allocated = bucket.get('actual_contribution')
            unallocated = bucket.get('unallocated_contribution', Decimal(0))
            platform_net = bucket.get('platform_net')
            payout = payouts_by_currency.get(currency)
            compared = cash_by_currency.get(currency, [])
            comparable = (platform_evidence_complete and currency not in unallocated_currencies and compared
                          and all(item['variance'] is not None for item in compared)
                          and (len(compared) == 1 or all(Decimal(item['variance']) == 0 for item in compared)))
            variance = payout - platform_net if comparable else None
            summary.append(
                {
                    'currency': currency,
                    'order_lines': bucket.get('order_lines', 0),
                    'allocated_contribution': format(allocated, 'f') if allocated is not None else None,
                    'unallocated_contribution': format(unallocated, 'f'),
                    'platform_net': format(platform_net, 'f') if platform_net is not None else None,
                    'payout_total': format(payout, 'f') if payout is not None else None,
                    'cash_variance_against_platform_net': format(variance, 'f') if variance is not None else None,
                }
            )

        blockers = []
        if not orders:
            blockers.append('no_confirmed_order_lines_in_scope')
        if any(item['status'] != 'reconciled' for item in result_orders):
            blockers.append('order_lines_need_evidence')
        if unmatched:
            blockers.append('unmatched_settlement_entries')
        if any(
            Decimal(item.get('unallocated_contribution', '0')) != 0
            for item in summary
        ):
            blockers.append('unallocated_business_costs')
        if not payouts:
            blockers.append('missing_payout_evidence')
        if unallocated_payouts:
            blockers.append('payout_allocation_missing')
        if payouts and (any(item['cash_variance_against_platform_net'] is None for item in summary)
                        or any(item['variance'] is None or Decimal(item['variance']) != 0 for item in cash_allocations)):
            blockers.append('cash_not_fully_matched_to_platform_net')
        result = {
            'schema': 'commerce-settlement-reconciliation-v1',
            'batch_id': row[0],
            'batch_sha256': row[1],
            'scope': scope,
            'synthetic': synthetic,
            'status': 'RECONCILED' if not blockers else 'HOLD',
            'blockers': blockers,
            'orders': result_orders,
            'order_evidence': order_evidence,
            'unmatched_entries': unmatched[:100],
            'unmatched_truncated': len(unmatched) > 100,
            'summary_by_currency': summary,
            'platform_accruals': _accrual_reports(accruals),
            'payout_entries': [_entry_reference(entry) for entry in payouts],
            'cash_allocations': cash_allocations,
            'unallocated_payouts': unallocated_payouts[:100],
            'payout_evidence_count': len(payouts),
            'data_source': 'operator_csv_import_unverified',
            'currency_conversion': False,
            'external_execution_allowed': False,
            'notice': '对账结果只依据已确认的本机订单和结算行；不证明平台回款到账。',
        }
        result['basis_sha256'] = digest({'settlement_source_sha256': digest(entries), 'result': result})
        return result

    def _statement(self, batch, result, generated_at, *, report=None):
        document = {
            'schema': 'commerce-settlement-statement-v1',
            'generated_at': generated_at,
            'batch': {
                key: batch[key]
                for key in (
                    'id',
                    'sha256',
                    'filename',
                    'status',
                    'scope',
                    'synthetic',
                    'row_count',
                    'valid_count',
                    'quarantined_count',
                    'accepted_count',
                    'duplicate_count',
                )
            },
            'quarantined': batch.get('quarantined', []),
            'reconciliation': result,
            'notice': '本机订单对账单；原始 CSV 正文、凭据、客户资料和回款账户均不包含。',
            'external_execution_allowed': False,
            'currency_conversion': False,
        }
        if report is not None:
            document['report'] = report
        return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)

    def _saved_report(self, batch_id, report_id):
        text(batch_id)
        text(report_id)
        with self.core.db() as db:
            row = db.execute(
                f'SELECT {REPORT_COLUMNS},content FROM settlement_reports WHERE batch_id=? AND id=?',
                (batch_id, report_id),
            ).fetchone()
        if not row:
            raise ValueError('settlement_report_not_found')
        report = dict(zip(REPORT_FIELDS, row))
        content = row[-1]
        if hashlib.sha256(content.encode('utf-8')).hexdigest() != report['sha256']:
            raise ValueError('settlement_report_integrity')
        return report, content

    def save_report(self, batch_id, expected_basis_sha256, idempotency_key):
        with self.core.atomic() as db:
            def make():
                batch = self.get(batch_id, include_report_versions=False)
                if batch['status'] not in ('confirmed', 'partial'):
                    raise ValueError('settlement_batch_not_confirmed')
                result = self.reconcile(batch_id)
                if result['basis_sha256'] != expected_basis_sha256:
                    raise ValueError('settlement_reconciliation_changed')
                existing = db.execute(
                    'SELECT id FROM settlement_reports WHERE batch_id=? AND basis_sha256=?',
                    (batch_id, expected_basis_sha256),
                ).fetchone()
                if existing:
                    return existing[0]
                version = db.execute(
                    'SELECT COALESCE(MAX(version),0)+1 FROM settlement_reports WHERE batch_id=?',
                    (batch_id,),
                ).fetchone()[0]
                ident = 'settlement_report_' + digest([batch_id, expected_basis_sha256])[:32]
                saved_at = datetime.now(timezone.utc).isoformat()
                content = self._statement(batch, result, saved_at, report={'id': ident, 'version': version})
                content_sha = hashlib.sha256(content.encode('utf-8')).hexdigest()
                db.execute('INSERT INTO settlement_reports VALUES (?,?,?,?,?,?,?,?)', (
                    ident, batch_id, version, expected_basis_sha256, result['status'], saved_at, content_sha, content,
                ))
                return ident

            ident = self._once(db, idempotency_key, {
                'action': 'report_save', 'batch_id': batch_id, 'basis_sha256': expected_basis_sha256,
            }, make)
            report, _ = self._saved_report(batch_id, ident)
            return report

    def export(self, batch_id, report_id=None, expected_basis_sha256=None):
        filename = 'settlement-statement-' + batch_id
        if report_id is not None:
            report, content = self._saved_report(batch_id, report_id)
            filename += f"-v{report['version']}"
            basis_sha = report['basis_sha256']
        else:
            result = self.reconcile(batch_id)
            batch = self.get(batch_id, include_report_versions=False)
            content = self._statement(batch, result, datetime.now(timezone.utc).isoformat())
            basis_sha = result['basis_sha256']
        if expected_basis_sha256 is not None and expected_basis_sha256 != basis_sha:
            raise ValueError('settlement_reconciliation_changed')
        return {
            'filename': filename + '.json',
            'media_type': 'application/json;charset=utf-8',
            'content': content,
            'sha256': hashlib.sha256(content.encode('utf-8')).hexdigest(),
            'external_execution_allowed': False,
            'currency_conversion': False,
        }

    def invoke(self, name, args):
        action = name.removeprefix('commerce_settlement_')
        return {
            'preview': self.preview,
            'get': self.get,
            'list': self.listing,
            'confirm': self.confirm,
            'reconcile': self.reconcile,
            'export': self.export,
            'report_save': self.save_report,
        }[action](**args)


def definitions(schema, string):
    return [
        (
            'commerce_settlement_preview',
            '预览本机结算CSV，隔离无效金额、币种、日期和重复记录；不换算币种或读取店铺。',
            schema(
                {
                    'filename': string,
                    'content': {
                        'type': 'string',
                        'minLength': 1,
                        'maxLength': 512000,
                    },
                    'scope': {'type': 'object'},
                    'synthetic': {'type': 'boolean'},
                    'field_mapping': {'type': 'object'},
                    'idempotency_key': string,
                },
                [
                    'filename',
                    'content',
                    'scope',
                    'synthetic',
                    'field_mapping',
                    'idempotency_key',
                ],
            ),
        ),
        (
            'commerce_settlement_get',
            '读取结算CSV预览、确认回执和隔离原因；不代表平台账单已核实。',
            schema({'batch_id': string}, ['batch_id']),
        ),
        (
            'commerce_settlement_list',
            '读取本机结算批次；不读取平台或回款账户。',
            schema({'synthetic': {'type': 'boolean'}}, ['synthetic']),
        ),
        (
            'commerce_settlement_confirm',
            '明确确认准确哈希的本机结算导入；原子去重，不修改店铺或账户。',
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
            'commerce_settlement_reconcile',
            '按同一范围核对销售、扣费、成本及回款。提供 report_id 时读回该批次的固定历史版本。',
            schema({'batch_id': string, 'report_id': string}, ['batch_id']),
        ),
        (
            'commerce_settlement_export',
            '只读导出当前对账单或 report_id 对应的本机历史版本。可校验当前显示的依据摘要。',
            schema({'batch_id': string, 'report_id': string, 'expected_basis_sha256': string}, ['batch_id']),
        ),
        (
            'commerce_settlement_report_save',
            '按准确的依据摘要保存本机对账报告历史版本。重试同一请求返回同一版本。',
            schema({'batch_id': string, 'expected_basis_sha256': string, 'idempotency_key': string},
                   ['batch_id', 'expected_basis_sha256', 'idempotency_key']),
        ),
    ]
