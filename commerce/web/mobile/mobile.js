(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  let deviceMode = false;
  let devices = [];
  let pendingDevice = null;
  const text = value => value == null ? '—' : String(value);
  const unavailable = message => {
    const node = $('error');
    node.textContent = message;
    node.hidden = false;
  };
  const clearMessages = () => {
    $('error').hidden = true;
    $('notice').hidden = true;
  };
  const showNotice = message => {
    $('notice').textContent = message;
    $('notice').hidden = false;
  };
  async function jsonRequest(url, method = 'GET', body) {
    const response = await fetch(url, {
      method,
      credentials: 'same-origin',
      headers: body ? {'Content-Type': 'application/json'} : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    const value = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(value.error || 'request_failed');
    return value;
  }
  async function ownerInvoke(tool, arguments_ = {}) {
    return jsonRequest('/v1/invoke', 'POST', {tool, arguments: arguments_, client: 'browser'});
  }
  function setConnection(label, tone = '') {
    const node = $('connection');
    node.textContent = label;
    node.className = 'status ' + tone;
  }
  function renderDevices() {
    const host = $('device-list');
    host.textContent = '';
    if (!devices.length) {
      const empty = document.createElement('p');
      empty.className = 'empty';
      empty.textContent = '尚未配对设备。';
      host.append(empty);
      return;
    }
    for (const device of devices) {
      const row = document.createElement('div');
      row.className = 'device-row';
      const copy = document.createElement('div');
      const name = document.createElement('strong');
      name.textContent = device.label;
      const detail = document.createElement('small');
      detail.textContent = `${device.kind} · ${device.state} · 修订 ${device.revision}`;
      copy.append(name, detail);
      row.append(copy);
      if (device.state === 'active') {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = '撤销';
        button.addEventListener('click', () => askRevoke(device));
        row.append(button);
      }
      host.append(row);
    }
  }
  function renderPairings(pairings) {
    const host = $('pairing-list');
    host.textContent = '';
    if (!pairings.length) {
      const empty = document.createElement('p');
      empty.className = 'empty';
      empty.textContent = '尚无配对码记录。';
      host.append(empty);
      return;
    }
    for (const pairing of pairings.slice(0, 8)) {
      const row = document.createElement('div');
      row.className = 'pairing-row';
      const copy = document.createElement('div');
      const name = document.createElement('strong');
      name.textContent = pairing.label;
      const detail = document.createElement('small');
      detail.textContent = `${pairing.kind} · ${pairing.state} · ${new Date(pairing.expires_at * 1000).toLocaleString('zh-CN')}`;
      copy.append(name, detail);
      row.append(copy);
      host.append(row);
    }
  }
  function renderTasks(projection) {
    const host = $('device-tasks');
    host.textContent = '';
    $('task-count').textContent = `${projection.visible} 条`;
    if (!projection.items.length) {
      const empty = document.createElement('p');
      empty.className = 'empty';
      empty.textContent = '没有与当前授权精确匹配的任务；其他任务只计入聚合。';
      host.append(empty);
      return;
    }
    const list = document.createElement('ul');
    list.className = 'task-list';
    for (const task of projection.items) {
      const row = document.createElement('li');
      const title = document.createElement('strong');
      title.textContent = task.title;
      const scope = document.createElement('p');
      scope.textContent = `${task.scope.platform} · ${task.scope.market} · ${task.scope.store_ref}`;
      const meta = document.createElement('div');
      meta.className = 'task-meta';
      const state = document.createElement('span');
      state.className = 'task-state';
      state.textContent = task.status;
      const ident = document.createElement('span');
      ident.textContent = '#' + task.short_id;
      meta.append(state, ident);
      row.append(title, scope, meta);
      list.append(row);
    }
    host.append(list);
  }
  async function loadOwner() {
    clearMessages();
    const [team, list] = await Promise.all([
      ownerInvoke('commerce_team_access_get'),
      ownerInvoke('commerce_mobile_device_list'),
    ]);
    const select = $('pair-member');
    select.textContent = '';
    const active = team.members.filter(member => member.state === 'active');
    if (!active.length) {
      const option = document.createElement('option');
      option.value = '';
      option.textContent = '没有已启用成员';
      select.append(option);
      select.disabled = true;
      $('pair-create-form').querySelector('button[type=submit]').disabled = true;
    } else {
      select.disabled = false;
      $('pair-create-form').querySelector('button[type=submit]').disabled = false;
      for (const member of active) {
        const option = document.createElement('option');
        option.value = member.id;
        option.textContent = member.label;
        select.append(option);
      }
    }
    devices = list.devices;
    renderDevices();
    renderPairings(list.pairings);
    $('owner-view').hidden = false;
    $('device-view').hidden = true;
    document.body.dataset.mode = 'owner';
    document.querySelector('.nav-device').href = '#devices-title';
    $('mode-badge').textContent = '负责人本机预览';
    setConnection('本机负责人已连接');
  }
  async function loadDevice() {
    const session = await jsonRequest('/v1/mobile/session');
    const data = await jsonRequest('/v1/mobile/data');
    deviceMode = true;
    $('owner-view').hidden = true;
    $('device-view').hidden = false;
    document.body.dataset.mode = 'device';
    document.querySelector('.nav-device').href = '#device-view';
    $('mode-badge').textContent = '已配对 · 最小作用域';
    $('device-member').textContent = session.member.label;
    $('device-label').textContent = `${session.device.label} · ${session.device.kind}`;
    $('queued').textContent = text(data.tasks.queued);
    $('running').textContent = text(data.tasks.running);
    $('attention').textContent = text(data.tasks.attention);
    const workerLabels = {running: '运行中', stopped_or_stale: '未心跳', stopped: '已停止', unknown: '状态未知'};
    $('worker').textContent = workerLabels[data.runtime.worker] || text(data.runtime.worker);
    renderTasks(data.task_projection);
    $('device-updated').textContent = '授权任务摘要与运行聚合已读取 · 不含完整业务 payload、金额、客户或凭据 · 远程动作关闭';
    setConnection('设备会话有效');
  }
  async function load() {
    clearMessages();
    try {
      await loadDevice();
      return;
    } catch (error) {
      if (error.message === 'mobile_device_revoked') {
        unavailable('设备已撤销，请回到负责人界面重新配对。');
        $('owner-view').hidden = true;
        $('device-view').hidden = true;
        setConnection('设备已撤销', 'danger');
        return;
      }
      if (!['mobile_device_session_required', 'authentication_required'].includes(error.message)) {
        unavailable('无法读取设备状态，请检查本机服务。');
        return;
      }
    }
    try {
      await loadOwner();
    } catch (error) {
      unavailable(error.message === 'authentication_required' ? '本机登录已失效，请从工作台重新打开。' : '无法读取配对配置：' + error.message);
      setConnection('连接失败', 'danger');
    }
  }
  $('pair-create-form').addEventListener('submit', async event => {
    event.preventDefault();
    clearMessages();
    const form = new FormData(event.currentTarget);
    const button = event.currentTarget.querySelector('button[type=submit]');
    button.disabled = true;
    try {
      const value = await ownerInvoke('commerce_mobile_pairing_create', {
        member_id: form.get('member_id'),
        label: form.get('label'),
        kind: form.get('kind'),
        ttl_seconds: 300,
        confirmed: true,
        idempotency_key: crypto.randomUUID(),
      });
      const output = $('pairing-code');
      output.textContent = value.pairing_code;
      output.hidden = false;
      showNotice('配对码已生成，5 分钟内有效且只能使用一次。');
      devices = value.devices;
      renderDevices();
      renderPairings(value.pairings);
    } catch (error) {
      unavailable('配对码生成失败：' + error.message);
    } finally {
      button.disabled = false;
    }
  });
  $('pair-use-form').addEventListener('submit', async event => {
    event.preventDefault();
    clearMessages();
    const button = event.currentTarget.querySelector('button[type=submit]');
    button.disabled = true;
    try {
      await jsonRequest('/v1/mobile/pair', 'POST', {code: new FormData(event.currentTarget).get('code'), label: '当前 PWA'});
      $('pairing-code').textContent = '';
      $('pairing-code').hidden = true;
      showNotice('当前设备配对成功。页面将切换到最小运行摘要。');
      await load();
    } catch (error) {
      unavailable('配对失败：' + error.message);
    } finally {
      button.disabled = false;
    }
  });
  $('device-logout').addEventListener('click', async () => {
    await jsonRequest('/v1/mobile/logout', 'POST', {}).catch(() => {});
    deviceMode = false;
    await load();
  });
  $('refresh-devices').addEventListener('click', async () => {
    try {
      const value = await ownerInvoke('commerce_mobile_device_list');
      devices = value.devices;
      renderDevices();
      renderPairings(value.pairings);
      showNotice('设备与配对记录已刷新。');
    } catch (error) {
      unavailable('刷新失败：' + error.message);
    }
  });
  function askRevoke(device) {
    pendingDevice = device;
    $('confirm-copy').textContent = `撤销“${device.label}”后，该设备会话立即失效。历史审计保留，不会撤回已经发生的本地任务。`;
    $('confirm-dialog').showModal();
  }
  $('confirm-dialog').addEventListener('close', async () => {
    if ($('confirm-dialog').returnValue !== 'confirm' || !pendingDevice) {
      pendingDevice = null;
      return;
    }
    const device = pendingDevice;
    pendingDevice = null;
    try {
      const value = await ownerInvoke('commerce_mobile_device_revoke', {
        device_id: device.id,
        expected_revision: device.revision,
        confirmed: true,
        idempotency_key: crypto.randomUUID(),
      });
      devices = value.devices;
      renderDevices();
      showNotice('设备已撤销，未来会话会立即失效。');
    } catch (error) {
      unavailable('撤销失败：' + error.message);
    }
  });
  window.addEventListener('online', () => { $('offline').hidden = true; void load(); });
  window.addEventListener('offline', () => { $('offline').hidden = false; });
  if (!navigator.onLine) $('offline').hidden = false;
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/mobile/sw.js', {scope: '/mobile/'}).catch(() => {});
  void load();
})();
