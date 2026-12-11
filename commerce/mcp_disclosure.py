"""Progressive MCP tool disclosure (--profile=compact / --toolset=<name>).

Reduces MCP tools/list wire overhead from ~348 KiB (588 tools) down to ~10-18 KiB
while preserving full on-demand discovery (commerce_tool_search) and server-side
validated invocation (commerce_tool_invoke) across every domain tool.
"""
import os

COMPACT_CORE = (
    'commerce_status',
    'commerce_dashboard',
    'commerce_orders_list',
    'commerce_products_list',
    'commerce_live_status',
    'commerce_live_alerts',
    'commerce_object_search',
    'commerce_unit_economics',
    'commerce_ozon_accrual_sync',
    'commerce_ozon_price_guard_read',
    'commerce_acceptance_index',
    'commerce_operating_health_get',
)

TOOLSET_PREFIXES = {
    'ops': (
        'commerce_status', 'commerce_dashboard', 'commerce_orders_list', 'commerce_products_list',
        'commerce_live_', 'commerce_ops_', 'commerce_operating_control_', 'commerce_operating_loop_',
        'commerce_ozon_price_guard_', 'commerce_order_fulfillment_', 'commerce_fulfillment_',
        'commerce_marketplace_adapters_status', 'commerce_marketplace_order_normalize',
        'commerce_m1_trial_cockpit_get',
        'commerce_compliance_', 'commerce_platform_oauth_status',
        'commerce_north_star_scorecard_get', 'commerce_phase5_alerts_',
        'commerce_canonical_', 'commerce_market_listing_upsert',
        'commerce_warehouse_', 'commerce_inbound_shipment_upsert',
        'commerce_channel_content_', 'commerce_channel_campaign_upsert',
    ),
    'sourcing': (
        'commerce_status', 'commerce_object_search', 'commerce_workspace_', 'commerce_product_evidence_',
        'commerce_ozon_selection_preflight', 'commerce_ozon_dual_economics', 'commerce_ozon_search_terms_',
        'commerce_unit_economics', 'commerce_cost_scenarios_', 'commerce_decision_check',
        'commerce_market_profiles_', 'commerce_market_compliance_', 'commerce_market_unit_economics',
        'commerce_companion_', 'commerce_channel_content_policy_evaluate',
    ),
    'listing': (
        'commerce_status', 'commerce_object_search', 'commerce_listing_', 'commerce_owner_review_',
        'commerce_ozon_price_guard_', 'commerce_catalog_', 'commerce_compliance_',
        'commerce_canonical_', 'commerce_market_listing_upsert',
    ),
    'finance': (
        'commerce_status', 'commerce_ozon_accrual_sync', 'commerce_settlement_', 'commerce_usage_',
        'commerce_operating_budget_', 'commerce_unit_economics', 'commerce_restock_plan',
        'commerce_order_import_', 'commerce_ozon_price_guard_read',
        'commerce_market_unit_economics', 'commerce_marketplace_export_preview',
        'commerce_marketplace_export_import', 'commerce_marketplace_export_history',
        'commerce_north_star_scorecard_get', 'commerce_warehouse_lots_get',
        'commerce_channel_content_policy_evaluate',
    ),
    'system': (
        'commerce_status', 'commerce_operating_health_', 'commerce_acceptance_', 'commerce_backup_',
        'commerce_release_preflight_get', 'commerce_model_', 'commerce_protocol_status',
        'commerce_platform_', 'commerce_team_access_',
    ),
}

META_TOOL_NAMES = frozenset({'commerce_tool_search', 'commerce_tool_invoke'})


def meta_definitions():
    return [
        (
            'commerce_tool_search',
            '按关键词或领域检索完整后台工具目录，返回精简参数摘要；配合 commerce_tool_invoke 按需调用全部能力，避免一次性加载 580+ 工具定义。',
            {
                'type': 'object',
                'properties': {
                    'query': {'type': 'string', 'maxLength': 100},
                    'toolset': {'type': 'string', 'enum': ['all', *TOOLSET_PREFIXES]},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 30},
                },
                'required': ['query'],
                'additionalProperties': False,
            },
        ),
        (
            'commerce_tool_invoke',
            '按精确工具名与参数透传调用后台工具；仍完整执行服务端参数校验、权限边界与幂等护栏。',
            {
                'type': 'object',
                'properties': {
                    'tool_name': {'type': 'string', 'minLength': 1, 'maxLength': 120},
                    'arguments': {'type': 'object'},
                },
                'required': ['tool_name'],
                'additionalProperties': False,
            },
        ),
    ]


def parse_mode(argv, environ=None):
    env = os.environ if environ is None else environ
    profile = env.get('COMMERCE_MCP_PROFILE', '').strip().lower()
    toolset = env.get('COMMERCE_MCP_TOOLSET', '').strip().lower()
    client = 'local'
    for arg in argv[1:]:
        if arg.startswith('--profile='):
            profile = arg.split('=', 1)[1].strip().lower()
        elif arg.startswith('--toolset='):
            toolset = arg.split('=', 1)[1].strip().lower()
        elif not arg.startswith('--') and client == 'local':
            client = arg
    if toolset in TOOLSET_PREFIXES:
        return client, 'toolset', toolset
    if profile == 'compact':
        return client, 'compact', None
    return client, 'full', None


def select_tools(all_tools, mode, toolset=None):
    if mode == 'full':
        return list(all_tools)
    if mode == 'compact':
        wanted = set(COMPACT_CORE)
        selected = [row for row in all_tools if row[0] in wanted]
        return [*meta_definitions(), *selected]
    prefixes = TOOLSET_PREFIXES.get(toolset, ())
    selected = [
        row for row in all_tools
        if any(row[0] == p or (p.endswith('_') and row[0].startswith(p)) for p in prefixes)
    ]
    return [*meta_definitions(), *selected]


def search_tools(all_tools, query, toolset='all', limit=15, read_only_check=None):
    q = str(query or '').strip().lower()
    tokens = [t for t in q.replace('_', ' ').split() if t]
    limit = max(1, min(int(limit or 15), 30))
    pool = all_tools
    if toolset in TOOLSET_PREFIXES:
        prefixes = TOOLSET_PREFIXES[toolset]
        pool = [r for r in all_tools if any(r[0] == p or (p.endswith('_') and r[0].startswith(p)) for p in prefixes)]
    scored = []
    for name, desc, schema in pool:
        hay = (name + ' ' + desc).lower()
        if tokens and not all(tok in hay for tok in tokens):
            continue
        score = sum(3 if tok in name.lower() else 1 for tok in tokens) if tokens else 1
        props = schema.get('properties') or {}
        req = list(schema.get('required') or [])
        scored.append((
            -score,
            name,
            {
                'name': name,
                'description': desc,
                'required': req,
                'parameters': sorted(props.keys())[:20],
                'read_only': bool(read_only_check(name)) if read_only_check else False,
            },
        ))
    scored.sort(key=lambda item: (item[0], item[1]))
    matches = [item[2] for item in scored[:limit]]
    return {
        'query': query,
        'toolset': toolset,
        'total_catalog': len(all_tools),
        'matched': len(scored),
        'returned': len(matches),
        'tools': matches,
    }
