"""Read-only exact object lookup across tasks, product cases and orders."""
import json
import re


CONTROL = re.compile(r'[\x00-\x1f\x7f]')
KIND_ORDER = {'task': 0, 'product': 1, 'order': 2}


def clean(value, limit=160):
    if not isinstance(value, str):
        return ''
    return CONTROL.sub(' ', value).strip()[:limit]


def definitions(schema, string):
    return [
        (
            'commerce_object_search',
            '按稳定ID、标题、SKU或订单号查找当前数据模式下的任务、商品和订单；只读并可返回原对象入口',
            schema(
                {
                    'query': {
                        'type': 'string',
                        'minLength': 2,
                        'maxLength': 120,
                    },
                    'demo': {'type': 'boolean'},
                    'member_id': {'type': 'string', 'maxLength': 160},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 40},
                },
                ['query', 'demo'],
            ),
        )
    ]


class ObjectSearch:
    def __init__(self, service):
        self.service = service
        self.core = service.core

    @staticmethod
    def _matches(needle, *values):
        return any(
            needle in value.casefold()
            for value in values
            if isinstance(value, str) and value
        )

    @staticmethod
    def _rank(item, needle):
        ident = item['id'].casefold()
        title = item['title'].casefold()
        if ident == needle:
            group = 0
        elif ident.startswith(needle):
            group = 1
        elif title.startswith(needle):
            group = 2
        elif needle in title:
            group = 3
        else:
            group = 4
        return group, KIND_ORDER[item['kind']], title, ident

    @staticmethod
    def _allowed(policy, scope):
        if policy is None:
            return True
        if not isinstance(scope, dict):
            return False
        for grant in policy['grants']:
            if (
                scope.get('platform') == grant['platform']
                and scope.get('store_ref') == grant['store_ref']
                and scope.get('market') == grant['market']
                and (
                    grant['case_id'] is None
                    or scope.get('case_id') == grant['case_id']
                )
            ):
                return True
        return False

    def search(self, query, demo, limit=24, member_id=None):
        if type(demo) is not bool:
            raise ValueError('object_search_invalid_mode')
        if type(limit) is not int or not 1 <= limit <= 40:
            raise ValueError('object_search_invalid_limit')
        if not isinstance(query, str):
            raise ValueError('object_search_invalid_query')
        query = query.strip()
        if (
            not 2 <= len(query) <= 120
            or query != clean(query, 120)
            or CONTROL.search(query)
        ):
            raise ValueError('object_search_invalid_query')
        policy = (
            self.service.team_access.reader_grants(member_id)
            if member_id is not None
            else None
        )
        needle = query.casefold()
        items = []
        with self.core.db() as db:
            exact_case_rows = db.execute(
                'SELECT id,connection,row_key,scope FROM org_cases '
                'WHERE lower(id)=lower(?) LIMIT 1',
                (query,),
            ).fetchall()
            recent_case_rows = db.execute(
                'SELECT id,connection,row_key,scope FROM org_cases '
                'ORDER BY rowid DESC LIMIT 1000'
            ).fetchall()
            exact_case_ids = {row[0] for row in exact_case_rows}
            case_rows = exact_case_rows + [
                row for row in recent_case_rows if row[0] not in exact_case_ids
            ]
            cases = {}
            for ident, connection, row_key, raw in case_rows:
                try:
                    scope = json.loads(raw)
                except (TypeError, json.JSONDecodeError):
                    continue
                cases[ident] = (connection or '', scope)
                if (scope.get('synthetic') is True) != demo:
                    continue
                store_ref = clean(scope.get('store_ref') or connection, 100)
                sku = clean(scope.get('sku'), 160)
                product_id = clean(scope.get('product_id'), 160)
                row_key = clean(scope.get('row_key') or row_key, 160)
                title = clean(
                    scope.get('label')
                    or sku
                    or product_id
                    or row_key
                    or ident,
                    160,
                )
                if not self._matches(
                    needle, ident, title, sku, product_id, row_key, store_ref
                ):
                    continue
                item = {
                        'kind': 'product',
                        'id': ident,
                        'short_id': ident[:8],
                        'title': title,
                        'status': 'candidate' if scope.get('product_id') is None else 'product',
                        'summary': ' · '.join(
                            value
                            for value in (
                                clean(scope.get('platform'), 32),
                                clean(scope.get('market'), 8),
                                store_ref,
                                sku,
                            )
                            if value
                        ),
                        'scope': {
                            'platform': clean(scope.get('platform'), 32),
                            'store_ref': store_ref,
                            'market': clean(scope.get('market'), 8),
                            'case_id': ident,
                            'sku': sku or None,
                        },
                        'route': {'tab': 'workspace', 'case_id': ident},
                        'source': 'organization_case',
                    }
                if self._allowed(policy, item['scope']):
                    items.append(item)

            exact_task_rows = db.execute(
                'SELECT id,payload,status FROM tasks '
                'WHERE lower(id)=lower(?) LIMIT 1',
                (query,),
            ).fetchall()
            recent_task_rows = db.execute(
                'SELECT id,payload,status FROM tasks '
                'ORDER BY rowid DESC LIMIT 1000'
            ).fetchall()
            exact_task_ids = {row[0] for row in exact_task_rows}
            task_rows = exact_task_rows + [
                row for row in recent_task_rows if row[0] not in exact_task_ids
            ]
            for task_id, payload, status in task_rows:
                try:
                    task = json.loads(payload)
                    data = task.get('input', {})
                except (TypeError, json.JSONDecodeError):
                    continue
                if not isinstance(data, dict):
                    continue
                if (data.get('demo') is True) != demo:
                    continue
                title = clean(data.get('title') or task.get('kind') or '任务', 160)
                kind = clean(task.get('kind'), 40) or 'task'
                if not self._matches(needle, task_id, title, kind):
                    continue
                case_id = data.get('organization_case')
                scope = None
                if isinstance(case_id, str) and case_id in cases:
                    connection, value = cases[case_id]
                    scope = {
                        'platform': clean(value.get('platform'), 32),
                        'store_ref': clean(value.get('store_ref') or connection, 100),
                        'market': clean(value.get('market'), 8),
                        'case_id': case_id,
                    }
                item = {
                        'kind': 'task',
                        'id': task_id,
                        'short_id': task_id[:8],
                        'title': title,
                        'status': clean(status, 40),
                        'summary': kind,
                        'scope': scope,
                        'route': {'tab': 'tasks', 'case_id': task_id},
                        'source': 'task_ledger',
                    }
                if self._allowed(policy, item['scope']):
                    items.append(item)

            imported = db.execute(
                'SELECT l.document,b.id,b.document FROM order_import_lines l '
                'JOIN order_import_batches b ON b.id=l.batch_id '
                "WHERE b.status IN ('confirmed','partial') "
                'ORDER BY b.created DESC LIMIT 2000'
            ).fetchall()
            for raw, batch_id, batch_raw in imported:
                try:
                    batch = json.loads(batch_raw)
                except (TypeError, json.JSONDecodeError):
                    continue
                if (batch.get('synthetic') is True) != demo:
                    continue
                try:
                    line = json.loads(raw)
                except (TypeError, json.JSONDecodeError):
                    continue
                ident = clean(
                    str(line.get('order_id', ''))
                    + ':'
                    + str(line.get('line_id', '')),
                    240,
                )
                title = clean(
                    str(line.get('order_id', ''))
                    + ' · '
                    + str(line.get('sku', '')),
                    160,
                )
                if not self._matches(
                    needle,
                    ident,
                    title,
                    clean(str(line.get('order_id', '')), 128),
                    clean(str(line.get('sku', '')), 160),
                ):
                    continue
                item = {
                        'kind': 'order',
                        'id': ident,
                        'short_id': ident[:12],
                        'title': title,
                        'status': 'imported',
                        'summary': '本机订单导入 · ' + clean(batch_id, 120),
                        'scope': {
                            'platform': clean(batch.get('scope', {}).get('platform'), 32),
                            'store_ref': clean(
                                batch.get('scope', {}).get('store_ref')
                                or batch.get('scope', {}).get('store_id'),
                                100,
                            ),
                            'market': clean(batch.get('scope', {}).get('market'), 8),
                        },
                        'route': {'tab': 'orders', 'case_id': ident},
                        'source': 'operator_csv_import_unverified',
                    }
                if self._allowed(policy, item['scope']):
                    items.append(item)

        orders = self.service.invoke(
            'commerce_orders_list',
            {
                'demo': demo,
                'platform': 'all',
                'store_id': 'all',
                'market': 'all',
                'query': '',
            },
            'local',
        ).get('orders', [])
        for order in orders:
            ident = clean(order.get('id'), 240)
            title = clean(
                order.get('product')
                or order.get('sku')
                or order.get('order_id')
                or ident,
                160,
            )
            if not self._matches(
                needle,
                ident,
                title,
                clean(order.get('order_id'), 160),
                clean(order.get('sku'), 300),
                clean(order.get('status'), 80),
            ):
                continue
            item = {
                    'kind': 'order',
                    'id': ident,
                    'short_id': ident[:12],
                    'title': title,
                    'status': clean(order.get('status'), 80),
                    'summary': ' · '.join(
                        value
                        for value in (
                            clean(order.get('platform'), 32),
                            clean(order.get('market'), 8),
                            clean(order.get('store_id'), 100),
                        )
                        if value
                    ),
                    'scope': {
                        'platform': clean(order.get('platform'), 32),
                        'store_ref': clean(order.get('store_id'), 100),
                        'market': clean(order.get('market'), 8),
                    },
                    'route': {'tab': 'orders', 'case_id': ident},
                    'source': clean(order.get('data_source'), 80)
                    or ('synthetic' if demo else 'live'),
                    'stale': bool(order.get('stale', False)),
                }
            if self._allowed(policy, item['scope']):
                items.append(item)

        items.sort(key=lambda item: self._rank(item, needle))
        deduplicated = []
        seen = set()
        for item in items:
            key = (item['kind'], item['id'], item['source'])
            if key in seen:
                continue
            seen.add(key)
            item.update(
                actions_enabled=False,
                external_execution_allowed=False,
            )
            deduplicated.append(item)
        return {
            'schema': 'commerce-object-search-v1',
            'query': query,
            'mode': 'demo' if demo else 'live',
            'items': deduplicated[:limit],
            'counts': {
                kind: sum(item['kind'] == kind for item in deduplicated)
                for kind in ('task', 'product', 'order')
            },
            'truncated': len(deduplicated) > limit,
            'read_only': True,
            'actions_enabled': False,
            'external_execution_allowed': False,
            'authorization': {
                'scope': 'member_read_summary_grants' if policy is not None else 'local_owner',
                'member_id': member_id,
                'policy_sha256': policy.get('sha256') if policy is not None else None,
                'matching_grant_count': len(policy['grants']) if policy is not None else None,
                'remote_access_enabled': False,
                'effective_allowed': False,
            },
        }

    def invoke(self, name, args):
        if name != 'commerce_object_search':
            raise ValueError('unknown_tool')
        return self.search(**args)
