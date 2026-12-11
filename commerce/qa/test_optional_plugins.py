"""Offline unit tests for commerce.optional_plugins registry and runtime gating."""
from __future__ import annotations

import http.client
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))

import mcp_server
import optional_plugins
import server
from optional_plugins import (
    CONFIG_FILENAME,
    ENV_VAR,
    MANIFEST_SCHEMA,
    MCP_ANNOTATIONS,
    PLUGINS,
    READ_ONLY,
    SCHEMA,
    TOOL_SPECS,
    OptionalPluginRegistry,
    definitions,
    parse_plugins_env,
)
from service import Commerce, S as SERVICE_STRING, TOOLS as SERVICE_TOOLS, schema as service_schema


class OptionalPluginsRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def test_declarative_plugins_and_optional_runtime_ids_are_consistent(self):
        self.assertEqual(set(PLUGINS.keys()), {'global_intel_3d', 'phone_wall'})
        runtime_doc = json.loads((ROOT / 'commerce' / 'optional-runtime.json').read_text(encoding='utf-8'))
        runtime_ids = {item['id'] for item in runtime_doc['components']}

        required_fields = {
            'id',
            'label',
            'description',
            'default_enabled',
            'routes',
            'nav_views',
            'mcp_tool_prefixes',
            'asset_bundles',
            'optional_runtime_ids',
        }
        seen_prefixes = set()
        seen_routes = set()
        seen_views = set()
        for pid, spec in PLUGINS.items():
            self.assertTrue(required_fields.issubset(spec.keys()))
            self.assertEqual(spec['id'], pid)
            self.assertTrue(spec['default_enabled'])
            self.assertTrue(set(spec['optional_runtime_ids']).issubset(runtime_ids))
            for prefix in spec['mcp_tool_prefixes']:
                self.assertNotIn(prefix, seen_prefixes)
                seen_prefixes.add(prefix)
            for route in spec['routes']:
                self.assertNotIn(route, seen_routes)
                seen_routes.add(route)
            for view in spec['nav_views']:
                self.assertNotIn(view, seen_views)
                seen_views.add(view)

        self.assertIn('intel-map.bundle.js', PLUGINS['global_intel_3d']['asset_bundles'])
        self.assertIn('/workspace/document/intel-map', PLUGINS['global_intel_3d']['routes'])
        self.assertIn('/phones', PLUGINS['phone_wall']['routes'])
        self.assertIn('/phone/fleet/status', PLUGINS['phone_wall']['routes'])

    def test_default_compat_vs_core_profile_via_env(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ENV_VAR, None)
            reg = OptionalPluginRegistry(self.state)
            st = reg.status()
            self.assertEqual(st['schema'], SCHEMA)
            self.assertEqual(st['profile'], 'compat')
            self.assertFalse(st['env_configured'])
            self.assertFalse(st['config_present'])
            self.assertEqual(reg.enabled_ids(), ['global_intel_3d', 'phone_wall'])
            self.assertTrue(reg.is_enabled('global_intel_3d'))
            self.assertTrue(reg.is_enabled('phone_wall'))
            self.assertEqual(reg.disabled_tool_prefixes(), [])

        with patch.dict(os.environ, {ENV_VAR: 'core'}, clear=False):
            reg_core = OptionalPluginRegistry(self.state)
            st_core = reg_core.status()
            self.assertEqual(st_core['profile'], 'core')
            self.assertTrue(st_core['env_configured'])
            self.assertEqual(reg_core.enabled_ids(), [])
            self.assertFalse(reg_core.is_enabled('global_intel_3d'))
            self.assertFalse(reg_core.is_enabled('phone_wall'))
            disabled = reg_core.disabled_tool_prefixes()
            self.assertIn('commerce_intel_', disabled)
            self.assertIn('commerce_worldmonitor_', disabled)
            self.assertIn('commerce_exposure_', disabled)
            self.assertIn('commerce_crawler_', disabled)
            self.assertIn('commerce_phone_', disabled)
            self.assertIn('commerce_mobile_', disabled)

    def test_env_custom_tokens_and_unknown_token_warning(self):
        reg_only_phone = OptionalPluginRegistry(self.state, environ={ENV_VAR: 'phone_wall'})
        self.assertEqual(reg_only_phone.enabled_ids(), ['phone_wall'])
        self.assertFalse(reg_only_phone.is_enabled('global_intel_3d'))
        self.assertTrue(reg_only_phone.is_enabled('phone_wall'))

        reg_delta_off = OptionalPluginRegistry(self.state, environ={ENV_VAR: 'compat,-global_intel_3d'})
        self.assertEqual(reg_delta_off.enabled_ids(), ['phone_wall'])

        reg_delta_on = OptionalPluginRegistry(self.state, environ={ENV_VAR: 'core,+global_intel_3d'})
        self.assertEqual(reg_delta_on.enabled_ids(), ['global_intel_3d'])

        # Strict left-to-right precedence: later disables/profiles override earlier tokens.
        self.assertEqual(
            parse_plugins_env('phone_wall,-phone_wall'),
            ('custom', {'global_intel_3d': False, 'phone_wall': False}, []),
        )
        self.assertEqual(
            OptionalPluginRegistry(self.state, environ={ENV_VAR: 'phone_wall,-phone_wall'}).enabled_ids(),
            [],
        )
        self.assertEqual(
            parse_plugins_env('phone_wall,none'),
            ('core', {'global_intel_3d': False, 'phone_wall': False}, []),
        )
        self.assertEqual(
            OptionalPluginRegistry(self.state, environ={ENV_VAR: 'phone_wall,none'}).enabled_ids(),
            [],
        )
        self.assertEqual(parse_plugins_env('none,compat'), ('compat', {}, []))
        self.assertEqual(
            OptionalPluginRegistry(self.state, environ={ENV_VAR: 'none,compat'}).enabled_ids(),
            ['global_intel_3d', 'phone_wall'],
        )
        self.assertEqual(parse_plugins_env('phone_wall,core'), ('core', {}, []))
        self.assertEqual(
            parse_plugins_env('none,+phone_wall'),
            ('core', {'global_intel_3d': False, 'phone_wall': True}, []),
        )

        profile, overrides, warnings = parse_plugins_env('nonexistent_plugin_xyz')
        self.assertIsNone(profile)
        self.assertEqual(overrides, {})
        self.assertEqual(warnings, ['unknown_env_plugin_token'])
        reg_warn = OptionalPluginRegistry(self.state, environ={ENV_VAR: 'nonexistent_plugin_xyz'})
        st_warn = reg_warn.status()
        self.assertEqual(st_warn['profile'], 'compat')
        self.assertEqual(st_warn['warnings'], ['unknown_env_plugin_token'])
        self.assertNotIn('nonexistent_plugin_xyz', json.dumps(st_warn))

    def test_persisted_optional_plugins_json_0600_toggle_and_reload(self):
        reg = OptionalPluginRegistry(self.state, environ={})
        updated = reg.set_enabled('global_intel_3d', False)
        config_path = self.state / CONFIG_FILENAME
        self.assertTrue(config_path.is_file())
        self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
        self.assertEqual(updated['updated'], {'id': 'global_intel_3d', 'enabled': False})
        self.assertFalse(updated['plugin']['enabled'])
        self.assertEqual(updated['plugin']['source'], 'config')
        self.assertEqual(reg.enabled_ids(), ['phone_wall'])

        # Reload with a brand-new instance and confirm persistence.
        reloaded = OptionalPluginRegistry(self.state, environ={})
        self.assertFalse(reloaded.is_enabled('global_intel_3d'))
        self.assertTrue(reloaded.is_enabled('phone_wall'))
        self.assertTrue(reloaded.status()['config_present'])

        # Re-enabling idempotently preserves 0600 permissions and state.
        reloaded.set_enabled('global_intel_3d', True)
        reloaded.set_enabled('global_intel_3d', True)
        self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
        self.assertTrue(OptionalPluginRegistry(self.state, environ={}).is_enabled('global_intel_3d'))

        # Explicit per-plugin env overrides take precedence over persisted toggles.
        forced_off = OptionalPluginRegistry(self.state, environ={ENV_VAR: 'compat,-global_intel_3d'})
        self.assertFalse(forced_off.is_enabled('global_intel_3d'))
        self.assertTrue(forced_off.is_enabled('phone_wall'))
        forced_none = OptionalPluginRegistry(self.state, environ={ENV_VAR: 'none'})
        self.assertEqual(forced_none.enabled_ids(), [])

        # In core profile, explicitly enabling one plugin persists while the other stays disabled.
        core_dir = self.state / 'core-mode'
        reg_core = OptionalPluginRegistry(core_dir, environ={ENV_VAR: 'core'})
        self.assertEqual(reg_core.enabled_ids(), [])
        reg_core.set_enabled('phone_wall', True)
        self.assertEqual(stat.S_IMODE((core_dir / CONFIG_FILENAME).stat().st_mode), 0o600)
        reg_core_reloaded = OptionalPluginRegistry(core_dir, environ={ENV_VAR: 'core'})
        self.assertEqual(reg_core_reloaded.enabled_ids(), ['phone_wall'])
        self.assertFalse(reg_core_reloaded.is_enabled('global_intel_3d'))

    def test_unknown_plugin_and_invalid_values_rejected(self):
        reg = OptionalPluginRegistry(self.state, environ={})
        for bad_id in ('unknown_plugin', '', 'global_intel', None, 123):
            with self.assertRaisesRegex(ValueError, 'unknown_optional_plugin'):
                reg.is_enabled(bad_id)  # type: ignore[arg-type]
            with self.assertRaisesRegex(ValueError, 'unknown_optional_plugin'):
                reg.set_enabled(bad_id, False)  # type: ignore[arg-type]

        for bad_enabled in (1, 0, 'true', 'false', None, []):
            with self.assertRaisesRegex(ValueError, 'invalid_optional_plugin_enabled'):
                reg.set_enabled('phone_wall', bad_enabled)  # type: ignore[arg-type]

        # Failed calls must not have created a config file.
        self.assertFalse((self.state / CONFIG_FILENAME).exists())

    def test_symlink_and_corrupt_config_rejected(self):
        target = self.state / 'outside.json'
        target.write_text('{"plugins": {"phone_wall": false}}\n', encoding='utf-8')
        link = self.state / CONFIG_FILENAME
        link.symlink_to(target)

        reg = OptionalPluginRegistry(self.state, environ={})
        with self.assertRaisesRegex(ValueError, 'optional_plugins_config_must_not_be_symlink'):
            reg.status()
        with self.assertRaisesRegex(ValueError, 'optional_plugins_config_must_not_be_symlink'):
            reg.set_enabled('phone_wall', False)

        link.unlink()
        link.write_text('{"plugins": {"unknown_id": true}}\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'optional_plugins_config_invalid'):
            reg.status()

        link.write_text('{"plugins": {"phone_wall": 1}}\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'optional_plugins_config_invalid'):
            reg.status()

        link.write_text('{not valid json', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'optional_plugins_config_invalid'):
            reg.status()

    def test_filter_mcp_tools_and_route_gating(self):
        sample_tuples = [
            ('commerce_status', 'core status', {}),
            ('commerce_orders_list', 'core orders', {}),
            ('commerce_intel_sources', 'intel sources', {}),
            ('commerce_worldmonitor_status', 'worldmonitor', {}),
            ('commerce_exposure_targets', 'exposure', {}),
            ('commerce_crawler_start', 'crawler', {}),
            ('commerce_phone_open', 'phone open', {}),
            ('commerce_mobile_command', 'mobile command', {}),
            ('commerce_optional_plugins_status', 'plugins status', {}),
        ]
        sample_dicts = [{'name': name, 'description': desc} for name, desc, _ in sample_tuples]

        reg = OptionalPluginRegistry(self.state, environ={})
        self.assertEqual(len(reg.filter_mcp_tools(sample_tuples)), len(sample_tuples))

        # Disable only global_intel_3d
        reg.set_enabled('global_intel_3d', False)
        names_tuples = [row[0] for row in reg.filter_mcp_tools(sample_tuples)]
        names_dicts = [row['name'] for row in reg.filter_mcp_tools(sample_dicts)]
        names_strings = reg.filter_mcp_tools([row[0] for row in sample_tuples])
        expected_no_intel = [
            'commerce_status',
            'commerce_orders_list',
            'commerce_phone_open',
            'commerce_mobile_command',
            'commerce_optional_plugins_status',
        ]
        self.assertEqual(names_tuples, expected_no_intel)
        self.assertEqual(names_dicts, expected_no_intel)
        self.assertEqual(names_strings, expected_no_intel)
        self.assertFalse(reg.is_route_enabled('/workspace/document/intel-map'))
        self.assertTrue(reg.is_route_enabled('/phones'))
        self.assertTrue(reg.is_route_enabled('/phone/fleet/status?id=abc'))
        self.assertTrue(reg.is_route_enabled('/v1/health'))

        # Disable both via core profile against full real service.TOOLS catalog
        reg_core = OptionalPluginRegistry(self.state / 'full-core', environ={ENV_VAR: 'core'})
        filtered_real = reg_core.filter_mcp_tools(SERVICE_TOOLS)
        filtered_names = {row[0] for row in filtered_real}
        self.assertIn('commerce_status', filtered_names)
        self.assertIn('commerce_dashboard', filtered_names)
        self.assertIn('commerce_orders_list', filtered_names)
        self.assertIn('commerce_ozon_accrual_sync', filtered_names)
        for forbidden_prefix in (
            'commerce_intel_',
            'commerce_worldmonitor_',
            'commerce_exposure_',
            'commerce_crawler_',
            'commerce_phone_',
            'commerce_mobile_',
        ):
            self.assertFalse(
                any(name.startswith(forbidden_prefix) for name in filtered_names),
                f'prefix {forbidden_prefix} leaked into filtered tools',
            )
        self.assertGreater(len(SERVICE_TOOLS) - len(filtered_real), 40)
        self.assertFalse(reg_core.is_route_enabled('/phones/'))
        self.assertFalse(reg_core.is_route_enabled('/phone/control'))
        self.assertFalse(reg_core.is_route_enabled('/workspace/document/intel-map'))
        self.assertTrue(reg_core.is_route_enabled('/v1/invoke'))

    def test_public_manifest_omits_asset_bundles_when_disabled_and_hides_paths(self):
        reg_compat = OptionalPluginRegistry(self.state, environ={})
        compat_manifest = reg_compat.public_manifest()
        self.assertEqual(compat_manifest['schema'], MANIFEST_SCHEMA)
        self.assertEqual(compat_manifest['enabled_plugins'], ['global_intel_3d', 'phone_wall'])
        self.assertEqual(compat_manifest['disabled_plugins'], [])
        self.assertIn('intelligence', compat_manifest['nav_views'])
        self.assertIn('phones', compat_manifest['nav_views'])
        self.assertEqual(compat_manifest['hidden_nav_views'], [])
        self.assertIn('intel-map.bundle.js', compat_manifest['asset_bundles'])
        self.assertIn('intel-map.bundle.js', compat_manifest['plugins']['global_intel_3d']['asset_bundles'])
        # Local filesystem paths must never leak into status or manifest.
        self.assertNotIn(str(self.state), json.dumps(compat_manifest))
        self.assertNotIn(str(self.state), json.dumps(reg_compat.status()))

        # Disable global_intel_3d: asset_bundles omitted on disabled entry and empty top-level.
        reg_compat.set_enabled('global_intel_3d', False)
        no_intel_manifest = reg_compat.public_manifest()
        self.assertEqual(no_intel_manifest['enabled_plugins'], ['phone_wall'])
        self.assertEqual(no_intel_manifest['disabled_plugins'], ['global_intel_3d'])
        self.assertEqual(no_intel_manifest['asset_bundles'], [])
        self.assertNotIn('asset_bundles', no_intel_manifest['plugins']['global_intel_3d'])
        self.assertEqual(no_intel_manifest['plugins']['global_intel_3d']['nav_views'], [])
        self.assertEqual(no_intel_manifest['plugins']['global_intel_3d']['routes'], [])
        self.assertIn('intelligence', no_intel_manifest['hidden_nav_views'])
        self.assertIn('exposure', no_intel_manifest['hidden_nav_views'])
        self.assertIn('phones', no_intel_manifest['nav_views'])
        self.assertNotIn('intel-map.bundle.js', json.dumps(no_intel_manifest))

        # Core profile: both disabled, no asset_bundles anywhere.
        reg_core = OptionalPluginRegistry(self.state / 'core-manifest', environ={ENV_VAR: 'core'})
        core_manifest = reg_core.public_manifest()
        self.assertEqual(core_manifest['enabled_plugins'], [])
        self.assertEqual(core_manifest['disabled_plugins'], ['global_intel_3d', 'phone_wall'])
        self.assertEqual(core_manifest['nav_views'], [])
        self.assertEqual(core_manifest['routes'], [])
        self.assertEqual(core_manifest['asset_bundles'], [])
        self.assertEqual(core_manifest['hidden_nav_views'], ['intelligence', 'exposure', 'phones'])
        self.assertNotIn('asset_bundles', core_manifest['plugins']['global_intel_3d'])
        self.assertNotIn('asset_bundles', core_manifest['plugins']['phone_wall'])
        self.assertNotIn('intel-map.bundle.js', json.dumps(core_manifest))

    def test_tool_specs_and_invoke_dispatch(self):
        spec_names = [spec['name'] for spec in TOOL_SPECS]
        self.assertEqual(spec_names, ['commerce_optional_plugins_status', 'commerce_optional_plugins_set'])
        self.assertEqual(READ_ONLY, frozenset({'commerce_optional_plugins_status'}))
        self.assertTrue(MCP_ANNOTATIONS['commerce_optional_plugins_status']['readOnlyHint'])
        self.assertFalse(MCP_ANNOTATIONS['commerce_optional_plugins_set']['readOnlyHint'])

        defs = definitions()
        self.assertEqual([name for name, _, _ in defs], spec_names)
        service_defs = definitions(service_schema, SERVICE_STRING)
        self.assertEqual(service_defs, defs)

        reg = OptionalPluginRegistry(self.state, environ={ENV_VAR: 'core'})
        # Optional plugin management tools themselves remain enabled even in core mode.
        for name in spec_names:
            self.assertTrue(reg.is_tool_enabled(name))

        status_plain = reg.invoke('commerce_optional_plugins_status', {})
        self.assertNotIn('manifest', status_plain)
        status_with_manifest = reg.invoke('commerce_optional_plugins_status', {'include_manifest': True})
        self.assertEqual(status_with_manifest['manifest']['schema'], MANIFEST_SCHEMA)

        set_res = reg.invoke('commerce_optional_plugins_set', {'plugin_id': 'phone_wall', 'enabled': True})
        self.assertEqual(set_res['enabled_ids'], ['phone_wall'])
        self.assertTrue(reg.is_enabled('phone_wall'))

        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            reg.invoke('commerce_optional_plugins_set', {'plugin_id': 'phone_wall'})
        with self.assertRaisesRegex(ValueError, 'invalid_include_manifest'):
            reg.invoke('commerce_optional_plugins_status', {'include_manifest': 'yes'})
        with self.assertRaisesRegex(ValueError, 'unknown_optional_plugin_tool'):
            reg.invoke('commerce_optional_plugins_delete', {})

    def test_module_exports_stable(self):
        self.assertIs(optional_plugins.OptionalPluginRegistry, OptionalPluginRegistry)
        self.assertIs(optional_plugins.PLUGINS, PLUGINS)
        self.assertIs(optional_plugins.TOOL_SPECS, TOOL_SPECS)


class OptionalPluginsWiringIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def _run_mcp_stdio(self, argv, messages, env_overrides):
        raw_in = io.BytesIO(('\n'.join(json.dumps(m) for m in messages) + '\n').encode('utf-8'))
        fake_stdin = type('FakeStdin', (), {'buffer': raw_in})()
        out = io.StringIO()
        with patch.dict(os.environ, {'COMMERCE_STATE': str(self.state), **env_overrides}, clear=False), \
                patch.object(mcp_server, 'ensure'), \
                patch.object(mcp_server, 'request', return_value={'ok': True}) as req, \
                patch.object(sys, 'stdin', fake_stdin), \
                patch.object(sys, 'stdout', out), \
                patch.object(sys, 'argv', argv):
            mcp_server.main()
        replies = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        return replies, req

    def test_service_gating_and_optional_plugins_tools_end_to_end(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ENV_VAR, None)
            app = Commerce(self.state)
            self.addCleanup(app.feishu_longconn.stop)
            st = app.invoke('commerce_optional_plugins_status', {'include_manifest': True}, 'test')
            self.assertEqual(st['profile'], 'compat')
            self.assertEqual(st['enabled_ids'], ['global_intel_3d', 'phone_wall'])
            self.assertIn('intel-map.bundle.js', st['manifest']['asset_bundles'])
            # Enabled in compat mode
            self.assertIn('sources', app.invoke('commerce_intel_sources', {}, 'test'))

            # Disable global_intel_3d via service tool -> fail-closed on intel tools, core & phone stay open
            updated = app.invoke(
                'commerce_optional_plugins_set',
                {'plugin_id': 'global_intel_3d', 'enabled': False},
                'test',
            )
            self.assertEqual(updated['enabled_ids'], ['phone_wall'])
            self.assertEqual(stat.S_IMODE((self.state / CONFIG_FILENAME).stat().st_mode), 0o600)
            for gated in ('commerce_intel_sources', 'commerce_worldmonitor_status', 'commerce_crawler_list'):
                with self.assertRaisesRegex(ValueError, 'optional_plugin_disabled'):
                    app.invoke(gated, {}, 'test')
            # Core tools and optional_plugins tools remain callable
            self.assertEqual(app.invoke('commerce_status', {}, 'test')['version'], '0.1.0')
            self.assertEqual(
                app.invoke('commerce_optional_plugins_status', {}, 'test')['disabled_ids'],
                ['global_intel_3d'],
            )

            # Disable phone_wall -> phone/mobile tools fail closed
            app.invoke('commerce_optional_plugins_set', {'plugin_id': 'phone_wall', 'enabled': False}, 'test')
            with self.assertRaisesRegex(ValueError, 'optional_plugin_disabled'):
                app.invoke('commerce_phone_open', {}, 'test')
            with self.assertRaisesRegex(ValueError, 'optional_plugin_disabled'):
                app.invoke(
                    'commerce_mobile_command',
                    {
                        'command': {'schema': 'commerce-mobile-command-v1', 'intent': 'status', 'text': 'check'},
                        'idempotency_key': 'syn-mobile-gated',
                    },
                    'test',
                )

    def test_http_server_route_gating_compat_vs_disabled(self):
        class StubPhone:
            def status(self):
                return {'online': False, 'mode': 'idle'}
            def control(self, data):
                return {'ok': True}

        class StubFleet:
            def status(self):
                return {'devices': []}
            def input(self, data):
                return {'ok': True}

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ENV_VAR, None)
            app = Commerce(self.state)
            self.addCleanup(app.feishu_longconn.stop)
            secret = 'synthetic-plugin-route-token'

            class TestHandler(server.Handler):
                service = app
                phone = StubPhone()
                fleet = StubFleet()

            TestHandler.secret = secret
            http_srv = server.CommerceHTTPServer(('127.0.0.1', 0), TestHandler)
            port_patch = patch.object(server, 'PORT', http_srv.server_port)
            port_patch.start()
            self.addCleanup(port_patch.stop)
            thread = threading.Thread(target=http_srv.serve_forever, daemon=True)
            thread.start()

            def shutdown():
                http_srv.shutdown()
                http_srv.server_close()
                thread.join(timeout=3)

            self.addCleanup(shutdown)

            def req(method, path, body=None, auth=True):
                headers = {'Host': f'127.0.0.1:{http_srv.server_port}'}
                if auth:
                    headers['Authorization'] = 'Bearer ' + secret
                raw = None
                if body is not None:
                    headers['Content-Type'] = 'application/json'
                    raw = json.dumps(body).encode('utf-8')
                conn = http.client.HTTPConnection('127.0.0.1', http_srv.server_port, timeout=5)
                try:
                    conn.request(method, path, body=raw, headers=headers)
                    resp = conn.getresponse()
                    return resp.status, resp.read().decode('utf-8', 'replace')
                finally:
                    conn.close()

            # Default compat mode allows optional routes.
            self.assertEqual(req('GET', '/phone/status')[0], 200)
            self.assertEqual(req('GET', '/phone/fleet/status')[0], 200)
            self.assertEqual(req('GET', '/phones')[0], 200)
            self.assertEqual(req('GET', '/workspace/document/intel-map')[0], 200)

            # Disable global_intel_3d -> /workspace/document/intel-map returns 403 JSON, legacy & health stay 200.
            app.optional_plugins.set_enabled('global_intel_3d', False)
            code, text = req('GET', '/workspace/document/intel-map')
            self.assertEqual(code, 403)
            self.assertEqual(json.loads(text), {'error': 'optional_plugin_disabled'})
            self.assertEqual(req('GET', '/workspace/document/legacy')[0], 200)
            self.assertEqual(req('GET', '/v1/health')[0], 200)

            # Disable phone_wall -> /phones, /phone/* GET/POST, and /phones?ticket=... return 403 JSON.
            app.optional_plugins.set_enabled('phone_wall', False)
            for path in ('/phones', '/phone/status', '/phone/fleet/status', '/phone/frame'):
                code, text = req('GET', path)
                self.assertEqual(code, 403, path)
                self.assertEqual(json.loads(text), {'error': 'optional_plugin_disabled'})
            for path in ('/phone/control', '/phone/fleet/input'):
                code, text = req('POST', path, body={'action': 'tap'})
                self.assertEqual(code, 403, path)
                self.assertEqual(json.loads(text), {'error': 'optional_plugin_disabled'})
            ticket = app.live.new_setup_ticket()
            code, text = req('GET', f'/phones?ticket={ticket}', auth=False)
            self.assertEqual(code, 403)
            self.assertEqual(json.loads(text), {'error': 'optional_plugin_disabled'})
            self.assertEqual(req('GET', '/v1/health')[0], 200)

    def test_mcp_server_filters_disabled_plugin_tools_in_full_and_compact_profiles(self):
        # Full profile under COMMERCE_PLUGINS=core omits optional plugin tools and annotates the 6 new tools.
        replies, req = self._run_mcp_stdio(
            ['mcp_server.py', 'test'],
            [
                {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2024-11-05'}},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}},
                {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'commerce_intel_sources', 'arguments': {}}},
            ],
            {ENV_VAR: 'core'},
        )
        listed = {t['name']: t for t in replies[1]['result']['tools']}
        self.assertIn('commerce_status', listed)
        self.assertIn('commerce_optional_plugins_status', listed)
        self.assertIn('commerce_optional_plugins_set', listed)
        self.assertIn('commerce_feishu_longconn_status', listed)
        self.assertIn('commerce_feishu_longconn_toggle', listed)
        self.assertTrue(listed['commerce_optional_plugins_status']['annotations']['readOnlyHint'])
        self.assertFalse(listed['commerce_optional_plugins_status']['annotations']['openWorldHint'])
        self.assertFalse(listed['commerce_optional_plugins_set']['annotations']['readOnlyHint'])
        self.assertFalse(listed['commerce_optional_plugins_set']['annotations']['openWorldHint'])
        self.assertTrue(listed['commerce_feishu_longconn_status']['annotations']['readOnlyHint'])
        self.assertFalse(listed['commerce_feishu_longconn_toggle']['annotations']['readOnlyHint'])
        self.assertTrue(listed['commerce_feishu_longconn_toggle']['annotations']['openWorldHint'])
        for prefix in ('commerce_intel_', 'commerce_worldmonitor_', 'commerce_exposure_', 'commerce_crawler_', 'commerce_phone_', 'commerce_mobile_'):
            self.assertFalse(any(name.startswith(prefix) for name in listed), f'{prefix} leaked in tools/list')
        # Direct call to disabled plugin tool fails closed before HTTP forwarding.
        self.assertTrue(replies[2]['result']['isError'])
        self.assertEqual(replies[2]['result']['content'][0]['text'], 'optional_plugin_disabled')
        req.assert_not_called()

        # Compact profile under COMMERCE_PLUGINS=core keeps core compact set and hides disabled tools in search/invoke.
        compact_replies, compact_req = self._run_mcp_stdio(
            ['mcp_server.py', 'test', '--profile=compact'],
            [
                {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2024-11-05'}},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}},
                {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'commerce_tool_search', 'arguments': {'query': 'worldmonitor'}}},
                {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'commerce_tool_invoke', 'arguments': {'tool_name': 'commerce_phone_open', 'arguments': {}}}},
                {'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call', 'params': {'name': 'commerce_tool_invoke', 'arguments': {'tool_name': 'commerce_optional_plugins_status', 'arguments': {}}}},
            ],
            {ENV_VAR: 'core'},
        )
        self.assertLess(len(compact_replies[1]['result']['tools']), 20)
        self.assertEqual(compact_replies[2]['result']['structuredContent']['tools'], [])
        self.assertTrue(compact_replies[3]['result']['isError'])
        self.assertEqual(compact_replies[3]['result']['content'][0]['text'], 'optional_plugin_disabled')
        self.assertFalse(compact_replies[4]['result']['isError'])
        compact_req.assert_called_once_with('commerce_optional_plugins_status', {}, 'test')


if __name__ == '__main__':
    unittest.main()
