"""Read-only negotiation across pinned MCP versions with retired A2UI/A2A fallbacks."""
import json

MCP_VERSIONS = ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25')


def definitions(schema, string):
    return [
        (
            'commerce_protocol_status',
            '只读协商 MCP 确切版本、子集与降级（A2UI/A2A 已退役回退标准表单与文本）；不证明原生渲染或外部执行',
            schema(
                {
                    'client': {
                        'type': 'object',
                        'description': 'Host declarations only; they are not verification evidence.',
                    }
                }
            ),
        )
    ]


def _text(value, name, limit):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError('protocol_invalid_' + name)
    return value


def _client(value):
    if value is None:
        return None
    keys = {'mcp_version', 'a2ui_version', 'a2ui_catalog_id', 'a2a_version', 'native_rendering'}
    if type(value) is not dict or set(value) - keys:
        raise ValueError('protocol_invalid_client')
    result = {}
    for name, limit in (
        ('mcp_version', 40),
        ('a2ui_version', 20),
        ('a2ui_catalog_id', 240),
        ('a2a_version', 20),
    ):
        if name in value:
            result[name] = _text(value[name], name, limit)
    if 'native_rendering' in value:
        if type(value['native_rendering']) is not bool:
            raise ValueError('protocol_invalid_client')
        result['native_rendering'] = value['native_rendering']
    if ('a2ui_version' in result) != ('a2ui_catalog_id' in result):
        raise ValueError('protocol_invalid_client')
    try:
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        raise ValueError('protocol_invalid_client') from None
    if len(encoded) > 4096:
        raise ValueError('protocol_invalid_client')
    return result


def _mcp(declared):
    requested = (declared or {}).get('mcp_version')
    selected = requested if requested in MCP_VERSIONS else '2024-11-05'
    return {
        'protocol': 'MCP',
        'supported_versions': list(MCP_VERSIONS),
        'requested_version': requested,
        'selected_version': selected,
        'downgraded': requested is not None and requested != selected,
        'reason': None if requested is None or requested == selected else 'unsupported_version_fallback',
        'subset': {'tools': True, 'resources': False, 'resource_subscriptions': False, 'server_push': False},
    }


def _a2ui(declared):
    version = (declared or {}).get('a2ui_version')
    catalog_id = (declared or {}).get('a2ui_catalog_id')
    return {
        'protocol': 'A2UI',
        'supported': [],
        'requested': {'version': version, 'catalog_id': catalog_id},
        'selected': {
            'mode': 'standard_cost_form',
            'version': None,
            'catalog_id': None,
            'fallback': 'standard_cost_form',
            'downgraded': version is not None or catalog_id is not None,
        },
        'unknown_component_policy': 'reject_or_readable_fallback',
        'arbitrary_html_or_scripts': False,
    }


def _a2a_protocol(declared):
    requested = (declared or {}).get('a2a_version')
    return {
        'protocol': 'A2A',
        'supported_versions': [],
        'requested_version': requested,
        'selected_version': None,
        'downgraded': requested is not None,
        'reason': 'protocol_retired',
        'subset': {
            'jsonrpc_polling': False,
            'context_followup': False,
            'same_task_continuation': False,
            'streaming': False,
            'push_notifications': False,
            'files': False,
            'proposal_apply': False,
        },
        'fallback': 'text_or_standard_form_outside_a2a',
    }


def status(client=None):
    declared = _client(client)
    mcp = _mcp(declared)
    a2ui_value = _a2ui(declared)
    a2a_value = _a2a_protocol(declared)
    native_claim = (declared or {}).get('native_rendering')
    return {
        'schema': 'commerce-protocol-negotiation-v1',
        'mcp': mcp,
        'a2ui': a2ui_value,
        'a2a': a2a_value,
        'host_native_rendering': {
            'declared': native_claim,
            'verification': 'not_verified_by_declaration',
            'requires_host_version_specific_acceptance': True,
        },
        'workspace_fallback': 'ordinary_html_form_and_text',
        'external_execution_allowed': False,
    }


def invoke(name, args):
    if name != 'commerce_protocol_status' or type(args) is not dict:
        raise ValueError('unknown_protocol_tool')
    if set(args) - {'client'}:
        raise ValueError('protocol_invalid_arguments')
    return status(**args)
