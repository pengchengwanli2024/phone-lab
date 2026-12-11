"""Declarative registry and runtime gating layer for optional heavy plugins.

Core commerce operations run without optional plugins. Heavy subsystems such as
3D Global Intelligence (``global_intel_3d``, including the 4.8 MB offline map
bundle) and Phone Wall (``phone_wall``, local ADB/scrcpy/CoreDevice/WDA bridge
and mobile command channel) are registered here so HTTP routes, workbench
navigation, deferred frontend asset bundles, and MCP tool disclosure can gate
them cleanly.

Configuration precedence (highest to lowest):
1. Explicit per-plugin tokens in ``COMMERCE_PLUGINS`` (e.g. ``none``,
   ``phone_wall``, ``core,+phone_wall``, ``compat,-global_intel_3d``).
2. Explicit per-plugin toggles persisted in ``<STATE>/optional-plugins.json``
   (written atomically with ``0600`` permissions).
3. Profile baseline: ``compat`` (default, keeps backward-compatible behavior
   with ``default_enabled``) or ``core`` (disables optional heavy plugins),
   selected via ``COMMERCE_PLUGINS=compat|core`` or config ``profile``.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import stat
import threading
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit
import uuid

SCHEMA = 'commerce-optional-plugins-v1'
MANIFEST_SCHEMA = 'commerce-optional-plugins-manifest-v1'
ENV_VAR = 'COMMERCE_PLUGINS'
CONFIG_FILENAME = 'optional-plugins.json'
PROFILES = ('compat', 'core')
DEFAULT_PROFILE = 'compat'
MAX_CONFIG_BYTES = 65536
_ALLOWED_CONFIG_KEYS = frozenset({'schema', 'profile', 'plugins', 'updated_at'})

PLUGINS: dict[str, dict[str, Any]] = {
    'global_intel_3d': {
        'id': 'global_intel_3d',
        'label': '3D 全球情报',
        'description': (
            '可选 3D 地球与全球情报插件：提供公开资讯源、全球态势仪表盘、'
            '实时航船与行情快照、经营关联评估及离线地理渲染包；关闭后不影响核心电商运营。'
        ),
        'default_enabled': True,
        'routes': (
            '/workspace/document/intel-map',
        ),
        'nav_views': (
            'intelligence',
            'exposure',
        ),
        'mcp_tool_prefixes': (
            'commerce_intel_',
            'commerce_worldmonitor_',
            'commerce_exposure_',
            'commerce_crawler_',
        ),
        'asset_bundles': (
            'intel-map.bundle.js',
            'intel-map.bundle.css',
            'intel-land.txt',
        ),
        'optional_runtime_ids': (
            'node-build',
            'crawler-runtime',
        ),
    },
    'phone_wall': {
        'id': 'phone_wall',
        'label': '多手机墙与控制',
        'description': (
            '可选本机多手机墙与受控桥接插件：提供 Android ADB/scrcpy 镜像、'
            'iPhone CoreDevice/WDA 预览控制、屏幕文本读取与本机手机指挥入口；关闭后不影响核心电商运营。'
        ),
        'default_enabled': True,
        'routes': (
            '/phones',
            '/phone/status',
            '/phone/frame',
            '/phone/stream',
            '/phone/control',
            '/phone/input',
            '/phone/settings',
            '/phone/scrcpy',
            '/phone/scrcpy/status',
            '/phone/fleet/status',
            '/phone/fleet/frame',
            '/phone/fleet/stream',
            '/phone/fleet/control',
            '/phone/fleet/input',
        ),
        'nav_views': (
            'phones',
        ),
        'mcp_tool_prefixes': (
            'commerce_phone_',
            'commerce_mobile_',
        ),
        'asset_bundles': (),
        'optional_runtime_ids': (
            'android-tools',
            'ios-tools',
            'media-tools',
        ),
    },
}

READ_ONLY = frozenset({'commerce_optional_plugins_status'})

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        'name': 'commerce_optional_plugins_status',
        'description': (
            '只读查看可选插件（3D 全球情报、多手机墙）的启停状态、生效来源、'
            '受控路由、导航视图与前端资源清单；不修改本机配置。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'include_manifest': {'type': 'boolean'},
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
        'name': 'commerce_optional_plugins_set',
        'description': (
            '显式启停单个可选插件（global_intel_3d 或 phone_wall）并持久化至本机 '
            '0600 配置文件 optional-plugins.json；不修改业务数据或外部店铺。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'plugin_id': {'type': 'string', 'enum': list(PLUGINS.keys())},
                'enabled': {'type': 'boolean'},
            },
            'required': ['plugin_id', 'enabled'],
            'additionalProperties': False,
        },
        'annotations': {
            'readOnlyHint': False,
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


def _normalize_route(route: str) -> str:
    path = urlsplit(str(route or '')).path
    if len(path) > 1:
        path = path.rstrip('/')
    return path


def _tool_name(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        name = entry.get('name')
        if isinstance(name, str):
            return name
        raise ValueError('invalid_mcp_tool_entry')
    if isinstance(entry, (tuple, list)) and entry and isinstance(entry[0], str):
        return entry[0]
    raise ValueError('invalid_mcp_tool_entry')


def _matches_prefix(tool_name: str, prefixes: Iterable[str]) -> bool:
    return any(tool_name == prefix or tool_name.startswith(prefix) for prefix in prefixes)


def parse_plugins_env(raw: str | None) -> tuple[str | None, dict[str, bool], list[str]]:
    """Parse ``COMMERCE_PLUGINS`` into ``(profile, env_overrides, warnings)``.

    Supported forms:
    - empty / unset -> ``(None, {}, [])`` (falls back to config profile or ``compat``)
    - ``compat`` / ``all`` -> ``('compat', {}, [])`` (profile baseline; config toggles apply)
    - ``core`` -> ``('core', {}, [])`` (profile baseline all-off; config opt-ins apply)
    - ``none`` -> ``('core', {pid: False, ...}, [])`` (hard-disables all optional plugins)
    - comma-separated plugin IDs -> explicit allowlist starting from ``core``
      (e.g. ``phone_wall`` enables only ``phone_wall``)
    - profile + delta tokens (e.g. ``compat,-global_intel_3d``, ``core,+phone_wall``)
    """
    text = str(raw or '').strip()
    if not text:
        return None, {}, []

    tokens = [part.strip().lower() for part in text.split(',') if part.strip()]
    if not tokens:
        return None, {}, []

    profile: str | None = None
    overrides: dict[str, bool] = {}
    warnings: list[str] = []
    saw_valid = False

    for token in tokens:
        if token in ('compat', 'all'):
            profile = 'compat'
            overrides.clear()
            saw_valid = True
        elif token == 'core':
            profile = 'core'
            overrides.clear()
            saw_valid = True
        elif token == 'none':
            profile = 'core'
            overrides = {pid: False for pid in PLUGINS}
            saw_valid = True
        elif token.startswith('+'):
            pid = token[1:].strip()
            if pid in PLUGINS:
                overrides[pid] = True
                saw_valid = True
            else:
                warnings.append('unknown_env_plugin_token')
        elif token.startswith('-'):
            pid = token[1:].strip()
            if pid in PLUGINS:
                overrides[pid] = False
                saw_valid = True
            else:
                warnings.append('unknown_env_plugin_token')
        elif token in PLUGINS:
            if profile is None:
                profile = 'custom'
                for pid in PLUGINS:
                    overrides.setdefault(pid, False)
            overrides[token] = True
            saw_valid = True
        else:
            warnings.append('unknown_env_plugin_token')

    if not saw_valid:
        return None, {}, sorted(set(warnings))

    if profile is None:
        # Only +/- tokens were provided: '-' starts from compat, '+' starts from core.
        profile = 'compat' if any(not value for value in overrides.values()) else 'core'

    return profile, overrides, sorted(set(warnings))


class OptionalPluginRegistry:
    """State-backed registry controlling optional plugin activation and gating."""

    def __init__(self, state_dir: str | Path, *, environ: Mapping[str, str] | None = None):
        if state_dir is None or str(state_dir).strip() == '':
            raise ValueError('optional_plugins_state_dir_required')
        self.state = Path(state_dir).resolve()
        self.path = self.state / CONFIG_FILENAME
        self._environ = environ
        self._lock = threading.RLock()

    def _env_value(self) -> str:
        env = os.environ if self._environ is None else self._environ
        return str(env.get(ENV_VAR, '') or '').strip()

    @staticmethod
    def _require_plugin_id(plugin_id: Any) -> str:
        if type(plugin_id) is not str or plugin_id not in PLUGINS:
            raise ValueError('unknown_optional_plugin')
        return plugin_id

    def _read_config(self) -> dict[str, Any]:
        if self.path.is_symlink():
            raise ValueError('optional_plugins_config_must_not_be_symlink')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        try:
            fd = os.open(self.path, flags)
        except FileNotFoundError:
            return {'plugins': {}}
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError('optional_plugins_config_must_not_be_symlink') from None
            raise ValueError('optional_plugins_config_unreadable') from None
        try:
            with os.fdopen(fd, 'rb') as stream:
                stat_result = os.fstat(stream.fileno())
                if not stat.S_ISREG(stat_result.st_mode) or stat_result.st_size > MAX_CONFIG_BYTES:
                    raise ValueError('optional_plugins_config_invalid')
                raw = stream.read(MAX_CONFIG_BYTES + 1)
        except ValueError:
            raise
        except OSError:
            raise ValueError('optional_plugins_config_unreadable') from None

        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError('optional_plugins_config_invalid')
        try:
            data = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError('optional_plugins_config_invalid') from None

        if type(data) is not dict or set(data) - _ALLOWED_CONFIG_KEYS:
            raise ValueError('optional_plugins_config_invalid')
        if 'schema' in data and data['schema'] != SCHEMA:
            raise ValueError('optional_plugins_config_invalid')
        if 'profile' in data and (type(data['profile']) is not str or data['profile'] not in PROFILES):
            raise ValueError('optional_plugins_config_invalid')
        if 'updated_at' in data and type(data['updated_at']) is not str:
            raise ValueError('optional_plugins_config_invalid')

        plugins = data.get('plugins', {})
        if type(plugins) is not dict:
            raise ValueError('optional_plugins_config_invalid')
        validated_plugins: dict[str, bool] = {}
        for key, value in plugins.items():
            if type(key) is not str or key not in PLUGINS or type(value) is not bool:
                raise ValueError('optional_plugins_config_invalid')
            validated_plugins[key] = value

        result: dict[str, Any] = {'plugins': validated_plugins}
        if 'profile' in data:
            result['profile'] = data['profile']
        if 'updated_at' in data:
            result['updated_at'] = data['updated_at']
        return result

    def _write_config(self, payload: dict[str, Any]) -> None:
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.is_symlink():
            raise ValueError('optional_plugins_config_must_not_be_symlink')
        document = {
            'schema': SCHEMA,
            'plugins': dict(payload.get('plugins', {})),
            'updated_at': _now_iso(),
        }
        if 'profile' in payload:
            document['profile'] = payload['profile']

        encoded = (json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')
        temp_path = self.state / f'.{CONFIG_FILENAME}.{os.getpid()}.{uuid.uuid4().hex}.tmp'
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(temp_path, flags, 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(encoded)
                stream.flush()
                os.fchmod(stream.fileno(), 0o600)
                os.fsync(stream.fileno())
            os.replace(temp_path, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            try:
                temp_path.unlink()
            except OSError:
                pass
            raise

    def _resolve(self) -> tuple[str, dict[str, tuple[bool, str]], list[str], bool, bool]:
        raw_env = self._env_value()
        env_profile, env_overrides, warnings = parse_plugins_env(raw_env)
        config = self._read_config()
        config_present = self.path.exists()
        config_plugins: dict[str, bool] = config.get('plugins', {})
        config_profile = config.get('profile')

        if env_profile is not None:
            effective_profile = env_profile
        elif config_profile in PROFILES:
            effective_profile = config_profile
        else:
            effective_profile = DEFAULT_PROFILE

        resolved: dict[str, tuple[bool, str]] = {}
        for pid, spec in PLUGINS.items():
            if pid in env_overrides:
                resolved[pid] = (env_overrides[pid], 'env')
            elif pid in config_plugins:
                resolved[pid] = (config_plugins[pid], 'config')
            elif effective_profile == 'core':
                resolved[pid] = (False, 'profile:core')
            else:
                resolved[pid] = (bool(spec['default_enabled']), f'profile:{effective_profile}')

        return effective_profile, resolved, warnings, bool(raw_env), config_present

    def status(self) -> dict[str, Any]:
        """Return full diagnostic status for optional plugins (no local paths or secrets)."""
        with self._lock:
            profile, resolved, warnings, env_configured, config_present = self._resolve()
        plugins_rows = []
        enabled_ids = []
        disabled_ids = []
        disabled_prefixes: list[str] = []

        for pid, spec in PLUGINS.items():
            enabled, source = resolved[pid]
            if enabled:
                enabled_ids.append(pid)
            else:
                disabled_ids.append(pid)
                for prefix in spec['mcp_tool_prefixes']:
                    if prefix not in disabled_prefixes:
                        disabled_prefixes.append(prefix)
            plugins_rows.append({
                'id': spec['id'],
                'label': spec['label'],
                'description': spec['description'],
                'default_enabled': bool(spec['default_enabled']),
                'enabled': enabled,
                'source': source,
                'routes': list(spec['routes']),
                'nav_views': list(spec['nav_views']),
                'mcp_tool_prefixes': list(spec['mcp_tool_prefixes']),
                'asset_bundles': list(spec['asset_bundles']),
                'optional_runtime_ids': list(spec['optional_runtime_ids']),
            })

        return {
            'schema': SCHEMA,
            'profile': profile,
            'default_profile': DEFAULT_PROFILE,
            'env_var': ENV_VAR,
            'env_configured': env_configured,
            'config_file': CONFIG_FILENAME,
            'config_present': config_present,
            'enabled_ids': enabled_ids,
            'disabled_ids': disabled_ids,
            'disabled_tool_prefixes': disabled_prefixes,
            'plugins': plugins_rows,
            'warnings': warnings,
        }

    def is_enabled(self, plugin_id: str) -> bool:
        """Return whether ``plugin_id`` is currently enabled; rejects unknown IDs."""
        pid = self._require_plugin_id(plugin_id)
        with self._lock:
            _, resolved, _, _, _ = self._resolve()
        return resolved[pid][0]

    def set_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        """Persist an explicit toggle for ``plugin_id`` in ``optional-plugins.json`` (0600)."""
        pid = self._require_plugin_id(plugin_id)
        if type(enabled) is not bool:
            raise ValueError('invalid_optional_plugin_enabled')
        with self._lock:
            config = self._read_config()
            plugins = dict(config.get('plugins', {}))
            plugins[pid] = enabled
            next_config = dict(config)
            next_config['plugins'] = plugins
            self._write_config(next_config)
            state = self.status()
        plugin_entry = next(item for item in state['plugins'] if item['id'] == pid)
        return {
            **state,
            'plugin': plugin_entry,
            'updated': {'id': pid, 'enabled': enabled},
        }

    def enabled_ids(self) -> list[str]:
        """Return enabled optional plugin IDs in canonical registry order."""
        with self._lock:
            _, resolved, _, _, _ = self._resolve()
        return [pid for pid in PLUGINS if resolved[pid][0]]

    def disabled_tool_prefixes(self) -> list[str]:
        """Return MCP tool prefixes belonging to currently disabled optional plugins."""
        with self._lock:
            _, resolved, _, _, _ = self._resolve()
        prefixes: list[str] = []
        for pid, spec in PLUGINS.items():
            if not resolved[pid][0]:
                for prefix in spec['mcp_tool_prefixes']:
                    if prefix not in prefixes:
                        prefixes.append(prefix)
        return prefixes

    def plugin_for_tool(self, tool_name: str) -> str | None:
        """Return owning optional plugin ID for ``tool_name``, or ``None`` for core tools."""
        if not isinstance(tool_name, str) or not tool_name:
            return None
        for pid, spec in PLUGINS.items():
            if _matches_prefix(tool_name, spec['mcp_tool_prefixes']):
                return pid
        return None

    def is_tool_enabled(self, tool_name: str) -> bool:
        """Return whether an MCP tool is allowed under the current plugin configuration."""
        owner = self.plugin_for_tool(tool_name)
        if owner is None:
            return True
        return self.is_enabled(owner)

    def filter_mcp_tools(self, tools: Iterable[Any]) -> list[Any]:
        """Filter MCP tool tuples, tool dicts, or tool names by disabled plugin prefixes."""
        prefixes = tuple(self.disabled_tool_prefixes())
        if not prefixes:
            return list(tools)
        filtered = []
        for entry in tools:
            name = _tool_name(entry)
            if not _matches_prefix(name, prefixes):
                filtered.append(entry)
        return filtered

    def plugin_for_route(self, route: str) -> str | None:
        """Return owning optional plugin ID for an HTTP route path, or ``None`` for core routes."""
        normalized = _normalize_route(route)
        for pid, spec in PLUGINS.items():
            if normalized in spec['routes']:
                return pid
        if normalized.startswith('/phone/'):
            return 'phone_wall'
        return None

    def is_route_enabled(self, route: str) -> bool:
        """Return whether an HTTP route is enabled under the current plugin configuration."""
        owner = self.plugin_for_route(route)
        if owner is None:
            return True
        return self.is_enabled(owner)

    def route_allowed(self, route: str) -> bool:
        """Alias for ``is_route_enabled`` used by HTTP route gating."""
        return self.is_route_enabled(route)

    def public_manifest(self) -> dict[str, Any]:
        """Frontend-safe projection for ``/v1/workbench`` or MCP readback.

        Hidden tabs are separated into ``hidden_nav_views`` and ``asset_bundles``
        is omitted for disabled plugins so the frontend skips heavy bundles
        (such as the 4.8 MB ``intel-map.bundle.js``).
        """
        state = self.status()
        enabled_plugins: list[str] = []
        disabled_plugins: list[str] = []
        nav_views: list[str] = []
        hidden_nav_views: list[str] = []
        routes: list[str] = []
        asset_bundles: list[str] = []
        plugins_view: dict[str, dict[str, Any]] = {}

        for item in state['plugins']:
            pid = item['id']
            if item['enabled']:
                enabled_plugins.append(pid)
                nav_views.extend(item['nav_views'])
                routes.extend(item['routes'])
                asset_bundles.extend(item['asset_bundles'])
                plugins_view[pid] = {
                    'id': pid,
                    'label': item['label'],
                    'description': item['description'],
                    'enabled': True,
                    'nav_views': list(item['nav_views']),
                    'routes': list(item['routes']),
                    'asset_bundles': list(item['asset_bundles']),
                }
            else:
                disabled_plugins.append(pid)
                hidden_nav_views.extend(item['nav_views'])
                plugins_view[pid] = {
                    'id': pid,
                    'label': item['label'],
                    'description': item['description'],
                    'enabled': False,
                    'nav_views': [],
                    'routes': [],
                }

        return {
            'schema': MANIFEST_SCHEMA,
            'profile': state['profile'],
            'enabled_plugins': enabled_plugins,
            'disabled_plugins': disabled_plugins,
            'nav_views': nav_views,
            'hidden_nav_views': hidden_nav_views,
            'routes': routes,
            'asset_bundles': asset_bundles,
            'plugins': plugins_view,
        }

    def invoke(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch Wave 2 MCP/service tool calls for optional plugin management."""
        payload = {} if args is None else args
        if type(payload) is not dict:
            raise ValueError('invalid_arguments')
        if name == 'commerce_optional_plugins_status':
            if set(payload) - {'include_manifest'}:
                raise ValueError('invalid_arguments')
            include_manifest = payload.get('include_manifest', False)
            if type(include_manifest) is not bool:
                raise ValueError('invalid_include_manifest')
            result = self.status()
            if include_manifest:
                result['manifest'] = self.public_manifest()
            return result
        if name == 'commerce_optional_plugins_set':
            if set(payload) != {'plugin_id', 'enabled'}:
                raise ValueError('invalid_arguments')
            return self.set_enabled(payload['plugin_id'], payload['enabled'])
        raise ValueError('unknown_optional_plugin_tool')
