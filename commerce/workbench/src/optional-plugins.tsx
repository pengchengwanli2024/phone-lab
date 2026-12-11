import { api, errorText } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';
import { useEffect, useState } from 'react';

export interface OptionalPluginEntry {
  id: string;
  label: string;
  description: string;
  default_enabled?: boolean;
  enabled: boolean;
  source?: string;
  nav_views?: string[];
  routes?: string[];
  asset_bundles?: string[];
}

export interface OptionalPluginsResponse {
  schema?: string;
  profile?: string;
  enabled_ids?: string[];
  disabled_ids?: string[];
  plugins?: OptionalPluginEntry[];
  manifest?: {
    profile?: string;
    enabled_plugins?: string[];
    disabled_plugins?: string[];
    nav_views?: string[];
    hidden_nav_views?: string[];
    plugins?: Record<string, OptionalPluginEntry>;
  };
}

export interface OptionalPluginState {
  loaded: boolean;
  profile: string;
  plugins: Record<string, OptionalPluginEntry>;
  hiddenNavViews: Set<string>;
}

export const OPTIONAL_ROUTE_PLUGIN: Record<string, string> = {
  intelligence: 'global_intel_3d',
  exposure: 'global_intel_3d',
  phones: 'phone_wall',
};

const FALLBACK_PLUGINS: Record<string, OptionalPluginEntry> = {
  global_intel_3d: {
    id: 'global_intel_3d',
    label: '3D 全球情报',
    description: '可选 3D 地球与全球情报插件；关闭后跳过 4.8 MB 离线地图包，不影响核心电商运营。',
    enabled: true,
    nav_views: ['intelligence', 'exposure'],
  },
  phone_wall: {
    id: 'phone_wall',
    label: '多手机墙与控制',
    description: '可选本机多手机墙与受控桥接插件；关闭后隐藏手机墙与控制入口，不影响核心电商运营。',
    enabled: true,
    nav_views: ['phones'],
  },
};

export function defaultPluginState(): OptionalPluginState {
  return {
    loaded: false,
    profile: 'compat',
    plugins: {
      global_intel_3d: { ...FALLBACK_PLUGINS.global_intel_3d },
      phone_wall: { ...FALLBACK_PLUGINS.phone_wall },
    },
    hiddenNavViews: new Set<string>(),
  };
}

export function parsePluginState(raw: OptionalPluginsResponse | null | undefined): OptionalPluginState {
  const base = defaultPluginState();
  if (!raw || typeof raw !== 'object') return base;
  const plugins: Record<string, OptionalPluginEntry> = { ...base.plugins };
  const hidden = new Set<string>();
  const rows = Array.isArray(raw.plugins)
    ? raw.plugins
    : raw.manifest?.plugins && typeof raw.manifest.plugins === 'object'
      ? Object.values(raw.manifest.plugins)
      : [];
  for (const row of rows) {
    if (!row || typeof row.id !== 'string' || !row.id) continue;
    const enabled = row.enabled !== false;
    plugins[row.id] = {
      ...(FALLBACK_PLUGINS[row.id] || { id: row.id, label: row.id, description: '', enabled }),
      ...row,
      enabled,
    };
    if (!enabled) {
      const views = Array.isArray(row.nav_views) && row.nav_views.length
        ? row.nav_views
        : Object.entries(OPTIONAL_ROUTE_PLUGIN).filter(([, pid]) => pid === row.id).map(([route]) => route);
      for (const view of views) hidden.add(view);
    }
  }
  if (Array.isArray(raw.manifest?.hidden_nav_views)) {
    for (const view of raw.manifest.hidden_nav_views) {
      if (typeof view === 'string' && view) hidden.add(view);
    }
  }
  if (Array.isArray(raw.disabled_ids)) {
    for (const pid of raw.disabled_ids) {
      if (plugins[pid]) plugins[pid] = { ...plugins[pid], enabled: false };
      for (const [route, owner] of Object.entries(OPTIONAL_ROUTE_PLUGIN)) {
        if (owner === pid) hidden.add(route);
      }
    }
  }
  return {
    loaded: true,
    profile: typeof raw.profile === 'string' ? raw.profile : typeof raw.manifest?.profile === 'string' ? raw.manifest.profile : 'compat',
    plugins,
    hiddenNavViews: hidden,
  };
}

export function disabledPluginForRoute(route: string, state: OptionalPluginState): OptionalPluginEntry | null {
  const leaf = route.replace('old:', '');
  if (!state.hiddenNavViews.has(leaf)) return null;
  const pid = OPTIONAL_ROUTE_PLUGIN[leaf];
  if (pid && state.plugins[pid]) return state.plugins[pid];
  return {
    id: pid || leaf,
    label: pid && FALLBACK_PLUGINS[pid] ? FALLBACK_PLUGINS[pid].label : leaf,
    description: '该可选插件当前处于关闭状态。',
    enabled: false,
  };
}

export function DisabledPluginView({
  plugin,
  onHome,
  onConnections,
}: {
  plugin: OptionalPluginEntry;
  onHome: () => void;
  onConnections?: () => void;
}) {
  return (
    <div className="r-page" data-disabled-plugin={plugin.id}>
      <div className="r-page-heading">
        <div>
          <h1>{plugin.label}</h1>
          <p>可选插件当前已停用；未加载对应扩展资源或设备接口。</p>
        </div>
        <Badge tone="gray">插件已停用</Badge>
      </div>
      <Panel title="模块当前不可用">
        <Empty>
          <p>{plugin.description}</p>
          <p>如需启用，请在“连接与授权”中显式开启，或调整本机 <code>COMMERCE_PLUGINS</code> / <code>optional-plugins.json</code> 配置。</p>
          <div className="r-actions" style={{ justifyContent: 'center', marginTop: 12 }}>
            <Button primary onClick={onHome}>返回运营台</Button>
            {onConnections && <Button onClick={onConnections}>连接与授权</Button>}
          </div>
        </Empty>
      </Panel>
    </div>
  );
}

export function OptionalPluginsCard({
  state,
  onUpdated,
}: {
  state?: OptionalPluginState;
  onUpdated?: (next: OptionalPluginState) => void;
}) {
  const [local, setLocal] = useState<OptionalPluginState>(state || defaultPluginState());
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [available, setAvailable] = useState(true);

  useEffect(() => { if (state) setLocal(state); }, [state]);

  async function refresh() {
    setBusy('refresh'); setError('');
    try {
      const res = await api<OptionalPluginsResponse>('commerce_optional_plugins_status', { include_manifest: true });
      const parsed = parsePluginState(res);
      setLocal(parsed); setAvailable(true); onUpdated?.(parsed);
    } catch (failure) {
      const code = failure instanceof Error ? failure.message : '';
      if (code === 'unknown_tool') setAvailable(false);
      else setError(errorText(failure));
    } finally { setBusy(''); }
  }

  useEffect(() => { if (!state?.loaded) void refresh(); }, []);

  async function toggle(pluginId: string, enabled: boolean) {
    setBusy(pluginId); setError('');
    try {
      const res = await api<OptionalPluginsResponse>('commerce_optional_plugins_set', { plugin_id: pluginId, enabled });
      const parsed = parsePluginState(res);
      setLocal(parsed); onUpdated?.(parsed);
    } catch (failure) {
      setError(errorText(failure));
    } finally { setBusy(''); }
  }

  if (!available) return null;
  const rows = Object.values(local.plugins);
  return (
    <Panel title="可选扩展插件" action={<Button disabled={!!busy} onClick={() => void refresh()}>刷新插件状态</Button>}>
      <p className="adoption-notice">核心电商功能无需可选插件。关闭重型插件（如 4.8 MB 3D 全球情报或手机墙）后将隐藏对应导航并跳过资源加载。当前模式：{local.profile}。</p>
      <ErrorNotice>{error}</ErrorNotice>
      <div className="r-table-wrap">
        <table className="data-table">
          <thead>
            <tr><th scope="col">插件</th><th scope="col">状态</th><th scope="col">操作</th></tr>
          </thead>
          <tbody>
            {rows.map(item => (
              <tr key={item.id}>
                <td><strong>{item.label}</strong><br /><small className="adoption-scope">{item.description}</small></td>
                <td><Badge tone={item.enabled ? 'success' : 'gray'}>{item.enabled ? '已启用' : '已停用'}</Badge>{item.source ? <small className="adoption-scope"> · {item.source}</small> : null}</td>
                <td>
                  <Button disabled={!!busy} onClick={() => void toggle(item.id, !item.enabled)}>
                    {busy === item.id ? '保存中…' : item.enabled ? '停用插件' : '启用插件'}
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}
