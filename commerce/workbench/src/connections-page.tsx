import { useCallback, useEffect, useRef, useState } from 'react';
import { callTool, errorMessage } from './api';
import { OptionalPluginsCard, type OptionalPluginState } from './optional-plugins';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

type Provider = { id: string; name: string; resources: string[]; notice: string };
type StoreConn = {
  store_id: string;
  platform: string;
  label: string;
  market?: string;
  configured?: boolean;
  scope_reviewed?: boolean;
  enabled?: boolean;
};
type LiveStatus = {
  configured?: boolean;
  orders_scope_confirmed?: boolean;
  feishu_test_verified?: boolean;
  feishu_received_confirmed?: boolean;
  notifications_enabled?: boolean;
};
type ChannelMode = { id: string; label: string; adapter_supported?: boolean };
type ChannelItem = {
  id: string;
  name: string;
  readiness: string;
  delivery_verified?: boolean;
  adapter_available?: boolean;
  credentials_present?: boolean;
  gateway_enabled?: boolean;
  runtime_status?: string;
  missing_fields?: string[];
  modes: ChannelMode[];
  binding: { mode: string; label?: string; selected?: boolean; revision: number };
};
type ChannelData = {
  probe_status?: string;
  profile?: string;
  profile_available?: boolean;
  shared_core_configured?: boolean;
  setup_command?: string;
  channels: ChannelItem[];
};
type FeishuLongConnStatus = {
  status: string;
  sdk_installed?: boolean;
  configured?: boolean;
  enabled?: boolean;
  connected?: boolean;
  thread_running?: boolean;
  runtime_state?: string;
  app_label?: string;
  allowlist_configured?: boolean;
  allowed_open_ids_count?: number;
  events_total?: number;
  install_hint?: string | null;
  last_error?: string | null;
  last_event?: { event_id: string; action?: string; status: string; decision?: string; updated_at?: string } | null;
};
type FeishuEvent = {
  event_id: string;
  event_type: string;
  action?: string;
  status: string;
  decision?: string;
  updated_at?: string;
};

const RESOURCE_NAMES: Record<string, string> = { orders: '订单', products: '商品', stock: '库存' };
const READINESS: Record<string, string> = {
  account_type_required: '请选择账号类型',
  not_selected: '尚未选择',
  adapter_missing: '适配器未就绪',
  authorization_required: '待授权',
  gateway_not_running: '客户端未运行',
  scope_and_delivery_not_verified: '范围与送达待核对',
  unsupported_account_type: '该类型尚未适配',
  unknown: '状态未知',
};
const RUNNING: Record<string, string> = {
  not_running: '未运行',
  stale: '状态已过期',
  connected_reported: '客户端报告连接',
  not_connected: '未连接',
  unknown: '未知',
};
const LONGCONN_STATUS: Record<string, string> = {
  connected: '长连接在线',
  connecting: '正在连接',
  reconnecting: '重连退避中',
  stopping: '正在停止',
  stopped: '未启动',
  error: '连接异常',
  not_configured: '待本机配置',
  dependency_missing: '缺少可选依赖 lark-oapi',
  disabled: '未启用',
};
const FORBIDDEN_LABEL_RE = new RegExp('bearer\\s|sk-[a-z0-9]{16}|-----BEGIN|https?:\\/\\/|\\/(?:U' + 'sers|home)\\/', 'i');

function isPendingProbe(data: ChannelData | null) {
  return ['pending', 'queued', 'running', 'starting'].includes(data?.probe_status || '');
}

export function ConnectionsPage({
  onNavigate,
  pluginState,
  onPluginStateChange,
}: {
  onNavigate: (tab: string) => void;
  pluginState?: OptionalPluginState;
  onPluginStateChange?: (next: OptionalPluginState) => void;
}) {
  const [providers, setProviders] = useState<Provider[]>([]);
  const [live, setLive] = useState<LiveStatus | null>(null);
  const [stores, setStores] = useState<StoreConn[] | null>(null);
  const [clients, setClients] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [wizardBusy, setWizardBusy] = useState('');

  const [channelData, setChannelData] = useState<ChannelData | null>(null);
  const [channelBusy, setChannelBusy] = useState(false);
  const [channelError, setChannelError] = useState('');
  const [editChannel, setEditChannel] = useState<{
    token: number;
    id: string;
    name: string;
    revision: number;
    modes: ChannelMode[];
    mode: string;
    label: string;
    selected: boolean;
    saving: boolean;
    error: string;
  } | null>(null);
  const [authChannel, setAuthChannel] = useState<ChannelItem | null>(null);
  const [clientDialog, setClientDialog] = useState<string | null>(null);

  const [feishu, setFeishu] = useState<FeishuLongConnStatus | null>(null);
  const [feishuUnavailable, setFeishuUnavailable] = useState(false);
  const [feishuEvents, setFeishuEvents] = useState<FeishuEvent[]>([]);
  const [feishuConfirm, setFeishuConfirm] = useState(false);
  const [feishuBusy, setFeishuBusy] = useState(false);
  const [feishuNotice, setFeishuNotice] = useState('');

  const genRef = useRef(0);
  const chanRevRef = useRef(0);
  const editTokenRef = useRef(0);
  const pollCountRef = useRef(0);
  const pollTimerRef = useRef<number | null>(null);
  const dialogOpenRef = useRef(false);
  dialogOpenRef.current = Boolean(editChannel || authChannel || clientDialog);

  const loadChannels = useCallback(async (refresh = false, poll = false) => {
    const rev = ++chanRevRef.current;
    if (!poll) pollCountRef.current = 0;
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    setChannelBusy(true);
    setChannelError('');
    try {
      const data = await callTool<ChannelData>('commerce_channel_status', refresh ? { refresh: true } : {});
      if (rev !== chanRevRef.current) return;
      if (!Array.isArray(data?.channels)) throw Error('invalid_channel_response');
      setChannelData(data);
      if (isPendingProbe(data) && pollCountRef.current < 10) {
        pollCountRef.current += 1;
        pollTimerRef.current = window.setTimeout(() => {
          pollTimerRef.current = null;
          if (!dialogOpenRef.current) void loadChannels(false, true);
        }, 1000);
      }
    } catch (e) {
      if (rev !== chanRevRef.current) return;
      setChannelData(null);
      setChannelError(errorMessage(e) === 'unknown_tool' ? '共享后台尚未加载渠道接入，请更新服务后刷新。' : '渠道状态未读到，请刷新重试。');
    } finally {
      if (rev === chanRevRef.current) setChannelBusy(false);
    }
  }, []);

  const loadFeishu = useCallback(async () => {
    try {
      const status = await callTool<FeishuLongConnStatus>('commerce_feishu_longconn_status', {});
      setFeishu(status);
      setFeishuUnavailable(false);
      try {
        const ev = await callTool<{ events?: FeishuEvent[] }>('commerce_feishu_longconn_events', { limit: 10, status: 'all' });
        setFeishuEvents(ev.events || []);
      } catch {
        setFeishuEvents([]);
      }
    } catch (e) {
      if (errorMessage(e) === 'unknown_tool') setFeishuUnavailable(true);
    }
  }, []);

  const load = useCallback(async () => {
    const gen = ++genRef.current;
    setBusy(true);
    setError('');
    const results = await Promise.allSettled([
      callTool<{ providers?: Provider[] }>('commerce_platform_catalog', {}),
      callTool<LiveStatus>('commerce_live_status', {}),
      callTool<{ stores?: StoreConn[] }>('commerce_platform_list', {}),
      callTool<{ clients?: Record<string, string> }>('commerce_status', {}),
    ]);
    if (gen !== genRef.current) return;
    setProviders(results[0].status === 'fulfilled' ? results[0].value.providers || [] : []);
    setLive(results[1].status === 'fulfilled' ? results[1].value : null);
    setStores(results[2].status === 'fulfilled' ? results[2].value.stores || [] : null);
    if (results[3].status === 'fulfilled') setClients(results[3].value.clients || {});
    const errs = results
      .slice(0, 3)
      .flatMap((r, i) => (r.status === 'rejected' ? [['平台目录', 'Ozon 与飞书', '平台连接状态'][i] + '：' + errorMessage(r.reason)] : []));
    setError(errs.join('；'));
    setBusy(false);
    void loadChannels(false, false);
    void loadFeishu();
  }, [loadChannels, loadFeishu]);

  useEffect(() => {
    void load();
    return () => {
      genRef.current += 1;
      chanRevRef.current += 1;
      if (pollTimerRef.current !== null) window.clearTimeout(pollTimerRef.current);
    };
  }, [load]);

  async function openWizard(kind: 'ozon' | 'platform' | 'model') {
    setWizardBusy(kind);
    setNotice('');
    try {
      const tool = kind === 'model' ? 'commerce_model_open_setup' : kind === 'ozon' ? 'commerce_live_open_setup' : 'commerce_platform_open_setup';
      const r = await callTool<{ opened?: boolean; status?: string }>(tool, {});
      setNotice(r.opened || r.status === 'opened_local_private_setup' ? '已请求打开本机私有向导，请在浏览器核对。' : '打开结果尚未确认，请检查本机浏览器。');
    } catch (e) {
      setNotice('未能打开私有向导：' + errorMessage(e));
    } finally {
      setWizardBusy('');
    }
  }

  function openChannelEdit(c: ChannelItem) {
    setAuthChannel(null);
    const token = ++editTokenRef.current;
    setEditChannel({
      token,
      id: c.id,
      name: c.name,
      revision: c.binding.revision,
      modes: c.modes,
      mode: c.binding.mode,
      label: c.binding.label || '',
      selected: Boolean(c.binding.selected),
      saving: false,
      error: '',
    });
  }

  function closeChannelEdit() {
    editTokenRef.current += 1;
    setEditChannel(null);
  }

  async function saveChannelEdit() {
    if (!editChannel || editChannel.saving) return;
    if (FORBIDDEN_LABEL_RE.test(editChannel.label)) {
      setEditChannel(prev => (prev && prev.token === editChannel.token ? { ...prev, error: '备注不能填写凭据或本机路径，请使用客户端授权向导。' } : prev));
      return;
    }
    const target = editChannel;
    setEditChannel(prev => (prev && prev.token === target.token ? { ...prev, saving: true, error: '' } : prev));
    try {
      await callTool('commerce_channel_configure', {
        channel: target.id,
        mode: target.mode,
        selected: target.selected,
        label: target.label.trim(),
        expected_revision: target.revision,
      });
      if (editTokenRef.current === target.token) {
        setEditChannel(null);
      }
      setNotice('接入选择已保存');
      await loadChannels(false, false);
    } catch (e) {
      const msg = errorMessage(e);
      const text = ['channel_configuration_conflict', 'channel_binding_conflict', 'channel_revision_conflict'].includes(msg)
        ? '配置已有新版本，当前输入仍保留。关闭后刷新并核对。'
        : '保存未确认，当前输入仍保留。请先刷新状态核对。';
      if (editTokenRef.current === target.token) {
        setEditChannel(prev => (prev && prev.token === target.token ? { ...prev, saving: false, error: text } : prev));
      } else {
        setNotice(text);
      }
    }
  }

  async function toggleFeishu(operation: 'start' | 'stop') {
    if (!feishuConfirm || feishuBusy) return;
    setFeishuBusy(true);
    setFeishuNotice('');
    try {
      const r = await callTool<{ status?: string; message?: string }>('commerce_feishu_longconn_toggle', { operation, confirmed: true });
      setFeishuConfirm(false);
      setFeishuNotice(r.message || (operation === 'start' ? '已请求启动飞书长连接。' : '已请求停止飞书长连接。'));
      await loadFeishu();
    } catch (e) {
      setFeishuNotice('操作未完成：' + errorMessage(e));
    } finally {
      setFeishuBusy(false);
    }
  }

  async function copySetupCommand() {
    const cmd = channelData?.setup_command;
    if (!cmd) return;
    try {
      await navigator.clipboard.writeText(cmd);
      setNotice('向导命令已复制');
    } catch {
      setNotice('未能复制，请选择命令手动复制。');
    }
  }

  const observed = channelData?.probe_status === 'observed';

  return (
    <div className="r-page connections-root">
      <div className="r-page-heading">
        <div>
          <h1>连接与授权</h1>
          <p className="muted">凭据在本机私有向导填写。配置、读取回执和通知收件分别核对。</p>
        </div>
        <div className="r-actions">
          <Button onClick={() => void load()} disabled={busy}>{busy ? '读取中…' : '刷新连接状态'}</Button>
        </div>
      </div>

      <ErrorNotice>{error}</ErrorNotice>
      {notice && <div className="adoption-notice" role="status">{notice}</div>}

      <Panel
        title="店铺与通知连接"
        action={
          <div className="r-actions">
            <Button data-connection-action="ozon-setup" onClick={() => void openWizard('ozon')} disabled={busy || wizardBusy !== ''}>配置 Ozon 与飞书</Button>
            <Button data-connection-action="platform-setup" onClick={() => void openWizard('platform')} disabled={busy || wizardBusy !== ''}>配置多平台只读连接</Button>
          </div>
        }
      >
        {busy && <p role="status" className="muted">正在读取连接状态…</p>}
        <div className="r-table-wrap">
          <table className="data-table">
            <thead>
              <tr><th>连接</th><th>配置与核对</th></tr>
            </thead>
            <tbody>
              <tr>
                <td>Ozon · 俄罗斯</td>
                <td>
                  {live ? (
                    <div className="r-actions">
                      <Badge>{live.configured ? '凭据字段已保存' : '凭据待填写'}</Badge>
                      <Badge>{live.orders_scope_confirmed ? '订单范围已核对' : '订单范围待核对'}</Badge>
                    </div>
                  ) : (
                    <Badge>状态未读到</Badge>
                  )}
                </td>
              </tr>
              <tr>
                <td>飞书单向通知</td>
                <td>
                  {live ? (
                    <div className="r-actions">
                      <Badge>{live.feishu_test_verified ? '接口测试已接收' : '接口测试未完成'}</Badge>
                      <Badge>{live.feishu_received_confirmed ? '群内收件已确认' : '群内收件未确认'}</Badge>
                      <Badge>{live.notifications_enabled ? '通知已开启' : '通知未开启'}</Badge>
                    </div>
                  ) : (
                    <Badge>状态未读到</Badge>
                  )}
                </td>
              </tr>
              {providers.map(provider => {
                const list = (stores || []).filter(s => s.platform === provider.id);
                return (
                  <tr key={provider.id}>
                    <td>{provider.name}</td>
                    <td>
                      {stores === null ? (
                        '连接状态未读到'
                      ) : !list.length ? (
                        '尚未配置连接'
                      ) : (
                        list.map(st => (
                          <div key={st.store_id} style={{ marginBottom: 6 }}>
                            <strong>{st.label}</strong>
                            {st.market ? ` · ${st.market}` : ''}
                            <div className="r-actions" style={{ marginTop: 4 }}>
                              <Badge>{st.configured ? '凭据字段已保存' : '凭据待补'}</Badge>
                              <Badge>{st.scope_reviewed ? '授权范围已核对' : '授权范围待核对'}</Badge>
                              <Badge>{st.enabled ? '允许手动读取' : '手动读取未启用'}</Badge>
                            </div>
                          </div>
                        ))
                      )}
                    </td>
                  </tr>
                );
              })}
              {!providers.length && (
                <tr>
                  <td>多平台目录</td>
                  <td>{busy ? '正在读取平台目录…' : '平台目录尚未读到'}</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <p className="muted">业务快照、手动读取与同步回执在店铺管理中查看；保存连接不会代替授权范围核对。</p>
        {providers.length > 0 && (
          <details>
            <summary>查看平台支持范围</summary>
            <div className="r-table-wrap">
              <table className="data-table">
                <thead><tr><th>平台</th><th>只读范围</th><th>口径与限制</th></tr></thead>
                <tbody>
                  {providers.map(p => (
                    <tr key={p.id}>
                      <td>{p.name}</td>
                      <td>{p.resources.map(r => RESOURCE_NAMES[r] || r).join('、')}</td>
                      <td>{p.notice}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
      </Panel>

      <Panel
        title="模型与本地服务"
        action={<Button onClick={() => void openWizard('model')} disabled={busy || wizardBusy !== ''}>管理模型</Button>}
      >
        <p className="muted">管理对话使用的本机或兼容模型服务。</p>
      </Panel>

      <section className="card r-panel" aria-label="消息渠道">
        <header>
          <h2>消息渠道</h2>
          <Button data-channel-action="refresh" onClick={() => void loadChannels(true, false)} disabled={channelBusy}>{channelBusy ? '检查中…' : '检查客户端'}</Button>
        </header>
        <ErrorNotice>{channelError}</ErrorNotice>
        {isPendingProbe(channelData) && <p role="status" className="muted">正在核对本机客户端…</p>}
        {channelData ? (
          <>
            {!observed && <div className="alert" role="status">本机诊断未确认，请检查客户端后重试。</div>}
            <p className="muted">
              {channelData.profile} · {!observed ? '共享业务核心状态未知' : channelData.shared_core_configured ? '共享业务核心已配置' : '共享业务核心待配置'}
            </p>
            <div className="r-table-wrap">
              <table className="data-table">
                <thead><tr><th>渠道</th><th>接入状态</th><th>操作</th></tr></thead>
                <tbody>
                  {channelData.channels.map(c => (
                    <tr key={c.id}>
                      <td>
                        <strong>{c.name}</strong>
                        <br />
                        <small className="muted">{c.modes.find(m => m.id === c.binding.mode)?.label || '账号类型待确认'}</small>
                      </td>
                      <td>
                        <div className="r-actions">
                          <Badge>{READINESS[c.readiness] || '状态未知'}</Badge>
                          <Badge tone={c.delivery_verified ? 'success' : 'gray'}>{c.delivery_verified ? '送达已核对' : '送达待核对'}</Badge>
                        </div>
                        <details>
                          <summary>诊断</summary>
                          <p className="muted">
                            适配代码：{!observed ? '未知' : c.adapter_available ? '已安装' : '未安装'}
                            <br />
                            凭据字段：{!observed ? '未知' : c.credentials_present ? '已配置' : '待授权'}
                            <br />
                            客户端：{!observed ? '未知' : c.gateway_enabled ? '已启用' : '未启用'}
                            <br />
                            运行状态：{observed ? RUNNING[c.runtime_status || 'unknown'] || '未知' : '未知'}
                            {c.missing_fields?.length ? <><br />待补字段：{c.missing_fields.join('、')}</> : null}
                          </p>
                        </details>
                      </td>
                      <td>
                        <div className="r-actions">
                          <Button data-channel-action="edit" data-channel={c.id} onClick={() => openChannelEdit(c)}>配置选择</Button>
                          <Button data-channel-action="authorize" data-channel={c.id} onClick={() => { closeChannelEdit(); setAuthChannel(c); }}>授权步骤</Button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : !channelError ? (
          <p role="status" className="muted">正在读取渠道状态…</p>
        ) : null}
      </section>

      {!feishuUnavailable && feishu && (
        <Panel
          title="飞书自建应用 WebSocket 长连接"
          action={<Button onClick={() => void loadFeishu()} disabled={feishuBusy}>刷新长连接</Button>}
        >
          {feishuNotice && <div className="adoption-notice" role="status">{feishuNotice}</div>}
          <div className="r-actions">
            <Badge tone={feishu.connected ? 'success' : 'gray'}>{LONGCONN_STATUS[feishu.status] || feishu.status}</Badge>
            <Badge>{feishu.sdk_installed ? 'SDK 已安装' : '缺少 lark-oapi'}</Badge>
            <Badge>{feishu.configured ? '本机应用凭据已配置' : '待本机私密配置'}</Badge>
            <Badge>白名单 {feishu.allowed_open_ids_count ?? 0} 人</Badge>
            <Badge>事件 {feishu.events_total ?? 0} 条</Badge>
          </div>
          {feishu.install_hint && <p className="muted">{feishu.install_hint}</p>}
          {feishu.last_error && <ErrorNotice>{feishu.last_error}</ErrorNotice>}
          <p className="muted">仅接收白名单负责人经哈希绑定的审批卡片（告警已阅、底价锁审批意图、上架预览确认），绝不接收密钥或自动发布/改价。</p>
          <div className="adoption-form">
            <label className="adoption-check">
              <input type="checkbox" checked={feishuConfirm} onChange={e => setFeishuConfirm(e.target.checked)} />
              <span>我确认仅使用本机私密配置启停飞书长连接</span>
            </label>
            <div className="r-actions">
              <Button onClick={() => void toggleFeishu('start')} disabled={!feishuConfirm || feishuBusy || !feishu.configured || !feishu.sdk_installed || Boolean(feishu.connected || feishu.thread_running)}>启动长连接</Button>
              <Button onClick={() => void toggleFeishu('stop')} disabled={!feishuConfirm || feishuBusy || !(feishu.connected || feishu.thread_running)}>停止长连接</Button>
            </div>
          </div>
          {feishuEvents.length > 0 && (
            <details>
              <summary>最近入站事件审计（{feishuEvents.length} 条）</summary>
              <div className="r-table-wrap">
                <table className="data-table">
                  <thead><tr><th>事件</th><th>动作</th><th>状态</th><th>结果</th></tr></thead>
                  <tbody>
                    {feishuEvents.map(ev => (
                      <tr key={ev.event_id}>
                        <td><code>{ev.event_id}</code></td>
                        <td>{ev.action || ev.event_type}</td>
                        <td><Badge>{ev.status}</Badge></td>
                        <td>{ev.decision || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </Panel>
      )}

      {pluginState && onPluginStateChange && (
        <OptionalPluginsCard state={pluginState} onUpdated={onPluginStateChange} />
      )}

      <Panel title="业务资料" action={<Button onClick={() => onNavigate('memory')}>资料与业务记忆</Button>}>
        <p className="muted">查看本机记忆条目、参考笔记与 SOP 流程。</p>
      </Panel>

      <details className="card r-panel">
        <summary>客户端调用记录</summary>
        <div className="r-table-wrap">
          <table className="data-table">
            <thead><tr><th>客户端</th><th>最近调用</th><th>操作</th></tr></thead>
            <tbody>
              {([['DeepSeek Harness', 'harness'], ['Hermes', 'hermes'], ['Codex', 'codex']] as const).map(([name, key]) => (
                <tr key={key}>
                  <td>{name}</td>
                  <td>{clients[key] ? new Date(clients[key]).toLocaleString() : '尚无调用记录'}</td>
                  <td><Button onClick={() => setClientDialog(key)}>连接方法</Button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="muted">调用记录仅表示访问过共享服务。</p>
      </details>

      {editChannel && (
        <Dialog title={`${editChannel.name} · 接入选择`} close={closeChannelEdit}>
          <div id="channel-editor" className="adoption-form">
            <label htmlFor="channel-mode">
              <span>账号类型</span>
              <select id="channel-mode" value={editChannel.mode} onChange={e => setEditChannel(prev => (prev ? { ...prev, mode: e.target.value, error: '' } : null))}>
                {editChannel.modes.map(m => (
                  <option key={m.id} value={m.id}>{m.label + (m.adapter_supported || m.id === 'undecided' ? '' : '（尚未适配）')}</option>
                ))}
              </select>
            </label>
            <label htmlFor="channel-label">
              <span>备注（不填写凭据）</span>
              <input
                id="channel-label"
                maxLength={60}
                value={editChannel.label}
                aria-invalid={editChannel.error ? 'true' : undefined}
                onChange={e => setEditChannel(prev => (prev ? { ...prev, label: e.target.value, error: '' } : null))}
              />
            </label>
            <label className="adoption-check" htmlFor="channel-selected">
              <input id="channel-selected" type="checkbox" checked={editChannel.selected} onChange={e => setEditChannel(prev => (prev ? { ...prev, selected: e.target.checked } : null))} />
              <span>选用此渠道</span>
            </label>
            <p className="muted">仅保存本项目的接入选择，授权在本机客户端完成。</p>
            <p id="channel-edit-error" role="alert" className={editChannel.error ? 'alert error' : undefined}>{editChannel.error}</p>
            <div className="r-actions">
              <Button id="channel-save" primary onClick={() => void saveChannelEdit()} disabled={editChannel.saving}>{editChannel.saving ? '保存中…' : '保存接入选择'}</Button>
            </div>
          </div>
        </Dialog>
      )}

      {authChannel && (
        <Dialog
          title={`${authChannel.name} · ${authChannel.modes.find(m => m.id === authChannel.binding.mode)?.adapter_supported ? '本机授权' : '接入条件'}`}
          close={() => setAuthChannel(null)}
        >
          {!authChannel.modes.find(m => m.id === authChannel.binding.mode)?.adapter_supported ? (
            <div className="adoption-form">
              <div className="alert" role="status">
                {authChannel.binding.mode === 'undecided' ? '请先选择微信账号类型。' : '当前客户端尚未提供所选账号类型的适配。'}
              </div>
              <div className="r-actions">
                <Button onClick={() => openChannelEdit(authChannel)}>修改接入选择</Button>
              </div>
            </div>
          ) : (
            <div className="adoption-form">
              {!observed ? (
                <div className="alert" role="status">共享服务配置状态未确认，请先检查客户端。</div>
              ) : !channelData?.shared_core_configured ? (
                <div className="alert" role="status">专用客户端的共享服务尚未配置，请先完成 commerce-bot 的 MCP 连接。</div>
              ) : null}
              <ol>
                <li>在本机终端运行客户端向导。</li>
                <li>选择该渠道，完成账号授权和允许的用户／群范围。</li>
                <li>返回此页检查客户端，再核对实际收发与送达。</li>
              </ol>
              <pre tabIndex={0}>{channelData?.setup_command || ''}</pre>
              {observed && !channelData?.profile_available && (
                <div className="alert" role="status">尚未找到项目客户端，请先完成 commerce-bot 配置。</div>
              )}
              <p className="muted">此入口不启动网关、不发送测试消息。</p>
              <div className="r-actions">
                <Button onClick={() => void copySetupCommand()}>复制向导命令</Button>
              </div>
            </div>
          )}
        </Dialog>
      )}

      {clientDialog && (
        <Dialog title={`${clientDialog === 'hermes' ? 'Hermes' : clientDialog === 'codex' ? 'Codex' : 'Harness'} 连接方法`} close={() => setClientDialog(null)}>
          <p>通过 MCP stdio 连接 commerce-backend。三个客户端都会调用同一个本机服务，并共享任务与简报。</p>
          <pre>{'commerce_status\ncommerce_dashboard\ncommerce_orders_list\ncommerce_task_create / get / list / cancel\ncommerce_knowledge_list / read / search'}</pre>
          <p className="muted">本机配置与验证结果见 commerce/README.md。客户端重载后发现新工具。</p>
        </Dialog>
      )}
    </div>
  );
}
