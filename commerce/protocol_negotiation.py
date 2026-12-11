"""Read-only negotiation across the pinned MCP, A2UI and A2A subsets."""
import json

from a2ui.cost import CATALOG_ID as A2UI_V1_CATALOG_ID, CONTRACT as A2UI_V1_CONTRACT
from protocols import a2a, a2ui

MCP_VERSIONS = ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25')
A2UI_STANDARD_CATALOG = a2ui.CATALOG
A2UI_LEGACY_VERSION = a2ui.VERSION
A2UI_NATIVE_VERSION = A2UI_V1_CONTRACT['catalog']['protocolVersion']
A2A_VERSION = a2a.agent_card('http://127.0.0.1').get('protocolVersion', '0.3.0')


def definitions(schema, string):
    return [
        (
            'commerce_protocol_status',
            '只读协商 MCP、A2UI 和 A2A 的确切版本、子集与降级；不证明原生渲染或外部执行',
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
        'subset': {'tools': True, 'resources': True, 'resource_subscriptions': False, 'server_push': False},
    }


def _a2ui(declared):
    version = (declared or {}).get('a2ui_version')
    catalog_id = (declared or {}).get('a2ui_catalog_id')
    if version == A2UI_NATIVE_VERSION and catalog_id == A2UI_V1_CATALOG_ID:
        selected = {
            'mode': 'native_cost_catalog',
            'version': A2UI_NATIVE_VERSION,
            'catalog_id': A2UI_V1_CATALOG_ID,
            'fallback': None,
            'downgraded': False,
        }
    elif version == A2UI_LEGACY_VERSION and catalog_id == A2UI_STANDARD_CATALOG:
        selected = {
            'mode': 'legacy_standard_catalog_subset',
            'version': A2UI_LEGACY_VERSION,
            'catalog_id': A2UI_STANDARD_CATALOG,
            'fallback': None,
            'downgraded': False,
        }
    else:
        selected = {
            'mode': 'standard_cost_form',
            'version': None,
            'catalog_id': None,
            'fallback': 'standard_cost_form',
            'downgraded': version is not None or catalog_id is not None,
        }
    return {
        'protocol': 'A2UI',
        'supported': [
            {
                'version': A2UI_NATIVE_VERSION,
                'catalog_id': A2UI_V1_CATALOG_ID,
                'subset': ['createSurface', 'Column', 'Text', 'NumberField', 'CurrencyField', 'Button'],
            },
            {
                'version': A2UI_LEGACY_VERSION,
                'catalog_id': A2UI_STANDARD_CATALOG,
                'subset': ['Text', 'Column', 'Row', 'Button', 'TextField', 'commerce.review_proposal'],
            },
        ],
        'requested': {'version': version, 'catalog_id': catalog_id},
        'selected': selected,
        'unknown_component_policy': 'reject_or_readable_fallback',
        'arbitrary_html_or_scripts': False,
    }


def _a2a_protocol(declared):
    requested = (declared or {}).get('a2a_version')
    selected = A2A_VERSION if requested in (None, A2A_VERSION) else None
    return {
        'protocol': 'A2A',
        'supported_versions': [A2A_VERSION],
        'requested_version': requested,
        'selected_version': selected,
        'downgraded': requested is not None and selected is None,
        'reason': None if selected else 'unsupported_version',
        'subset': {
            'jsonrpc_polling': True,
            'context_followup': True,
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
