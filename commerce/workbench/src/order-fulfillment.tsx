import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { api, errorText, newKey } from './api';
import { Button, Badge, Dialog, ErrorNotice } from './ui';
import type { ImportBatch } from './adoption-types';
import { OrderPackageEvidence } from './order-package-evidence';
import './order-fulfillment.css';

type OrderRow = Record<string, string | number>;
type InventoryRow = {
  warehouse: string;
  available_quantity: string;
  source_ref: string;
  observed_at: string;
  source_sha256: string;
};
type PackageRow = { package_ref: string; quantity: string };
type TaskCandidate = { id: string; title: string; kind: string; status: string };
type SourceKind = 'stock' | 'purchase' | 'inventory_review';
type Branch = {
  kind: SourceKind;
  quantity: number;
  allocations?: { warehouse: string; quantity: number; source_ref: string; source_sha256: string }[];
};
type PackagePlan = {
  package_ref: string;
  line_id: string;
  sku: string;
  quantity: number;
  sources: { kind: SourceKind; quantity: number; warehouse?: string; source_ref?: string; reason?: string }[];
};
export type FulfillmentPlan = {
  id: string;
  sha256: string;
  status: 'ready_for_packing' | 'purchase_required' | string;
  source_status: 'current' | 'stale';
  stale_reason: string | null;
  inventory_checks?: { warehouse: string; status: 'current' | 'stale' | 'future' }[];
  order: { id: string; order_id: string; line_id: string; sku: string; quantity: number; source_sha256: string; record_sha256: string };
  task_link: { linked: boolean; task_id: string | null; reason: string | null };
  branches: Branch[];
  packages: PackagePlan[];
  inventory_verified: false;
  stock_reserved: false;
  purchase_submitted: false;
  package_created: false;
  carrier_submitted: false;
  external_execution_allowed: false;
  created_at: string;
};

const stateText: Record<string, string> = {
  ready_for_packing: '库存已覆盖，可继续装箱',
  purchase_required: '库存不足，需补采购尾单',
  stale: '需核对来源',
};
const branchText = { stock: '库存分支', purchase: '采购尾单', inventory_review: '待核对库存' };
const errorMessages: Record<string, string> = {
  order_fulfillment_inventory_required: '至少填写一条库存证据。',
  order_fulfillment_duplicate_inventory: '同一仓库与 SKU 只能填写一条库存证据。',
  order_fulfillment_inventory_sku_mismatch: '库存证据的 SKU 必须与当前订单行一致。',
  order_fulfillment_duplicate_package: '包裹编号不能重复。',
  order_fulfillment_package_scope_mismatch: '包裹的订单行或 SKU 与当前订单不一致。',
  order_fulfillment_package_quantity_mismatch: '各包裹数量合计必须等于订单数量。',
  order_fulfillment_task_scope_mismatch: '原任务不属于当前订单版本。',
  order_fulfillment_source_changed: '订单来源已变化，请重新读取订单。',
  order_fulfillment_idempotency_conflict: '本次请求已用于另一组履约内容，请重新填写。',
};
const taskStatusText: Record<string, string> = {
  queued: '待执行', running: '执行中', completed: '已完成', partial: '部分完成',
  awaiting_input: '待输入', failed: '失败', interrupted: '已中断', unknown: '结果未知',
  cancelled: '已取消',
};

function localDate(value = new Date()) {
  const two = (part: number) => String(part).padStart(2, '0');
  return `${value.getFullYear()}-${two(value.getMonth() + 1)}-${two(value.getDate())}T${two(value.getHours())}:${two(value.getMinutes())}`;
}

function packageDefaults(quantity: number): PackageRow[] {
  return [{ package_ref: 'PACKAGE-1', quantity: String(quantity) }];
}

function sourceTimestamp(value: string) {
  const parsed = new Date(value);
  return Number.isFinite(parsed.getTime()) ? parsed.toISOString() : '';
}

function orderLabel(row: OrderRow) {
  return String(row.id || `${row.order_id ?? ''}:${row.line_id ?? ''}`);
}

function messageFor(failure: unknown) {
  const code = failure instanceof Error ? failure.message : '';
  return errorMessages[code] || errorText(failure);
}

export function OrderFulfillmentDialog({ batch, row, demo, initialPlanId = '', close, onPlan }: {
  batch?: ImportBatch | null;
  row?: OrderRow | null;
  demo: boolean;
  initialPlanId?: string;
  close: () => void;
  onPlan?: (plan: FulfillmentPlan) => void;
}) {
  const quantity = Math.max(1, Number(row?.quantity) || 1);
  const [inventory, setInventory] = useState<InventoryRow[]>([{
    warehouse: '',
    available_quantity: '',
    source_ref: '',
    observed_at: localDate(),
    source_sha256: '',
  }]);
  const [packages, setPackages] = useState<PackageRow[]>(() => packageDefaults(quantity));
  const [taskId, setTaskId] = useState('');
  const [taskCandidates, setTaskCandidates] = useState<TaskCandidate[]>([]);
  const [taskLoading, setTaskLoading] = useState(false);
  const [taskError, setTaskError] = useState('');
  const [plan, setPlan] = useState<FulfillmentPlan | null>(null);
  const [planId, setPlanId] = useState(initialPlanId);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const request = useRef('');
  const generation = useRef(0);
  const taskGeneration = useRef(0);
  const taskListId = useId();
  const taskHelpId = useId();

  async function readPlan(id = initialPlanId) {
    if (!id.trim() || loading) return;
    const current = ++generation.current;
    setLoading(true);
    setError('');
    setNotice('');
    try {
      const value = await api<FulfillmentPlan>('commerce_order_fulfillment_get', { plan_id: id.trim() });
      if (current !== generation.current) return;
      setPlan(value);
      setPlanId(value.id);
      onPlan?.(value);
    } catch (failure) {
      if (current === generation.current) setError(messageFor(failure));
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }

  useEffect(() => {
    if (initialPlanId) void readPlan(initialPlanId);
    return () => { generation.current++; };
  }, []);

  useEffect(() => {
    if (!row || !batch) return;
    const current = ++taskGeneration.current;
    setTaskLoading(true);
    setTaskError('');
    api<{ items: TaskCandidate[] }>('commerce_order_fulfillment_tasks', {
      demo,
      platform: batch.scope.platform,
      store_id: batch.scope.store_ref,
      market: batch.scope.market,
      order_id: orderLabel(row),
      expected_source_sha256: String(row.source_sha256),
      import_batch_id: batch.id,
    }).then(value => {
      if (current === taskGeneration.current) setTaskCandidates(value.items);
    }).catch(() => {
      if (current === taskGeneration.current) {
        setTaskCandidates([]);
        setTaskError('未能读取同订单任务候选；仍可粘贴准确任务 ID。');
      }
    }).finally(() => {
      if (current === taskGeneration.current) setTaskLoading(false);
    });
    return () => { taskGeneration.current++; };
  }, [batch?.id, row?.id, row?.source_sha256]);

  function changeInventory(index: number, key: keyof InventoryRow, value: string) {
    setInventory(rows => rows.map((entry, position) => position === index ? { ...entry, [key]: value } : entry));
  }

  function changePackage(index: number, key: keyof PackageRow, value: string) {
    setPackages(rows => rows.map((entry, position) => position === index ? { ...entry, [key]: value } : entry));
  }

  function synthetic() {
    const available = Math.max(0, quantity - 1);
    setInventory([{
      warehouse: 'SYN-WH',
      available_quantity: String(available),
      source_ref: 'synthetic:stock:current',
      observed_at: localDate(),
      source_sha256: 'a'.repeat(64),
    }]);
    setPackages(quantity > 1
      ? [{ package_ref: 'PACKAGE-1', quantity: '1' }, { package_ref: 'PACKAGE-2', quantity: String(quantity - 1) }]
      : packageDefaults(quantity));
    setTaskId('');
    setError('');
    setNotice('已填入合成库存证据。');
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || !batch || !row) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const body = {
        demo,
        platform: batch.scope.platform,
        store_id: batch.scope.store_ref,
        market: batch.scope.market,
        order_id: orderLabel(row),
        expected_source_sha256: String(row.source_sha256),
        import_batch_id: batch.id,
        ...(taskId.trim() ? { task_id: taskId.trim() } : {}),
        inventory: inventory.map(entry => ({
          warehouse: entry.warehouse.trim(),
          sku: String(row.sku),
          available_quantity: Number(entry.available_quantity),
          source_ref: entry.source_ref.trim(),
          observed_at: sourceTimestamp(entry.observed_at),
          source_sha256: entry.source_sha256.trim().toLowerCase(),
        })),
        packages: packages.map(entry => ({
          package_ref: entry.package_ref.trim(),
          line_id: String(row.line_id),
          sku: String(row.sku),
          quantity: Number(entry.quantity),
        })),
      };
      request.current ||= newKey();
      const value = await api<FulfillmentPlan>('commerce_order_fulfillment_prepare', {
        ...body,
        idempotency_key: request.current,
      });
      request.current = '';
      setPlan(value);
      setPlanId(value.id);
      setNotice(`履约分支已保存为 ${value.id}。`);
      onPlan?.(value);
    } catch (failure) {
      setError(messageFor(failure));
    } finally {
      setBusy(false);
    }
  }

  const packageTotal = packages.reduce((total, entry) => total + (Number(entry.quantity) || 0), 0);
  return <Dialog title={row ? `规划履约 · ${orderLabel(row)}` : '读取履约分支'} close={close} initialFocus={row ? 'input[name="warehouse-0"]' : 'input[name="fulfillment-plan-id"]'}>
    {row && batch ? <>
      <section className="r-of-order" aria-labelledby="of-order-title">
        <div>
          <h3 id="of-order-title">{String(row.order_id)} · 行 {String(row.line_id)}</h3>
          <p>{String(row.sku)} · 数量 {quantity} · {batch.scope.platform} / {batch.scope.market}</p>
        </div>
        <Badge>{batch.scope.store_ref}</Badge>
        <code>{String(row.source_sha256).slice(0, 16)}…</code>
      </section>
      <p className="r-of-boundary">库存证据需核对。此处仅保存分支和包裹草稿。</p>
      <form className="r-of-form" aria-label="订单履约分支输入" onSubmit={submit}>
        <fieldset disabled={busy}>
          <legend>库存证据</legend>
          <p className="r-of-help">按填写顺序分配可售数量。同一仓库与 SKU 只能出现一次。</p>
          <div className="r-of-evidence-list">
            {inventory.map((entry, index) => <fieldset className="r-of-row" key={index}>
              <legend>库存证据 {index + 1}</legend>
              <label className="ui-field">仓库<input name={`warehouse-${index}`} autoFocus={index===0} required maxLength={160} value={entry.warehouse} onChange={event=>changeInventory(index,'warehouse',event.target.value)} /></label>
              <label className="ui-field">可售数量<input name={`available-${index}`} type="number" min="0" max="1000000" step="1" inputMode="numeric" required value={entry.available_quantity} onChange={event=>changeInventory(index,'available_quantity',event.target.value)} /></label>
              <label className="ui-field r-of-wide">来源引用<input name={`source-ref-${index}`} required maxLength={1000} value={entry.source_ref} onChange={event=>changeInventory(index,'source_ref',event.target.value)} placeholder="库存页面、导出文件与行号或截图索引" /></label>
              <label className="ui-field">核对时间<input name={`observed-at-${index}`} type="datetime-local" required value={entry.observed_at} onChange={event=>changeInventory(index,'observed_at',event.target.value)} /></label>
              <label className="ui-field">来源 SHA-256<input name={`source-sha-${index}`} required pattern="[a-fA-F0-9]{64}" maxLength={64} spellCheck={false} autoCapitalize="none" autoCorrect="off" value={entry.source_sha256} onChange={event=>changeInventory(index,'source_sha256',event.target.value)} /></label>
              {inventory.length > 1 && <div className="r-of-row-actions"><Button onClick={()=>setInventory(rows=>rows.filter((_,position)=>position!==index))}>移除此库存证据</Button></div>}
            </fieldset>)}
          </div>
          <Button onClick={()=>setInventory(rows=>[...rows,{warehouse:'',available_quantity:'',source_ref:'',observed_at:localDate(),source_sha256:''}])} disabled={inventory.length>=50}>添加库存证据</Button>
        </fieldset>
        <fieldset disabled={busy}>
          <legend>包裹拆分</legend>
          <div className="r-of-package-list">
            {packages.map((entry, index) => <div className="r-of-package" key={index}>
              <label className="ui-field">包裹编号<input name={`package-ref-${index}`} required maxLength={160} value={entry.package_ref} onChange={event=>changePackage(index,'package_ref',event.target.value)} /></label>
              <label className="ui-field">数量<input name={`package-quantity-${index}`} type="number" min="1" max="1000000" step="1" inputMode="numeric" required value={entry.quantity} onChange={event=>changePackage(index,'quantity',event.target.value)} /></label>
              {packages.length > 1 && <Button aria-label={`移除包裹 ${entry.package_ref || index + 1}`} onClick={()=>setPackages(rows=>rows.filter((_,position)=>position!==index))}>移除</Button>}
            </div>)}
          </div>
          <p className={packageTotal === quantity ? 'r-of-total' : 'r-of-total is-invalid'} role="status">包裹合计 {packageTotal} / 订单 {quantity}</p>
          <Button onClick={()=>setPackages(rows=>[...rows,{package_ref:`PACKAGE-${rows.length+1}`,quantity:'1'}])} disabled={packages.length>=100}>添加包裹</Button>
        </fieldset>
        <label className="ui-field">关联原任务（选填）<input name="task-id" list={taskListId} maxLength={160} value={taskId} onChange={event=>setTaskId(event.target.value)} placeholder="从当前订单任务中选择，或粘贴准确任务 ID" aria-describedby={taskHelpId} spellCheck={false} autoCapitalize="none" autoCorrect="off" /></label>
        <datalist id={taskListId}>{taskCandidates.map(task=><option key={task.id} value={task.id}>{task.title} · {taskStatusText[task.status] || task.status}</option>)}</datalist>
        <small id={taskHelpId} className={`r-of-help${taskError ? ' is-warning' : ''}`}>{taskError || (taskLoading ? '正在按当前订单、店铺和来源版本查找原任务…' : taskCandidates.length ? `已找到 ${taskCandidates.length} 个同订单任务；也可粘贴其他准确任务 ID。` : '当前订单尚无任务候选；也可粘贴其他准确任务 ID。')}</small>
        {notice && <p className="r-feedback" role="status">{notice}</p>}
        <div className="r-form-actions">
          <Button primary type="submit" disabled={busy}>{busy?'正在建立履约分支…':'建立履约分支'}</Button>
          {demo && <Button onClick={synthetic} disabled={busy}>填入合成示例</Button>}
        </div>
      </form>
    </> : <section className="r-of-lookup" aria-label="读取已有履约计划">
      <label className="ui-field">履约计划 ID<input name="fulfillment-plan-id" autoFocus value={planId} onChange={event=>setPlanId(event.target.value)} maxLength={80} placeholder="fulfillment_plan_…" /></label>
      <Button onClick={()=>void readPlan(planId)} disabled={loading||!planId.trim()}>{loading?'正在读取…':'读取履约计划'}</Button>
    </section>}
    <ErrorNotice>{error}</ErrorNotice>
    {plan && <FulfillmentPlanView key={`${plan.id}:${demo}`} plan={plan} demo={demo} />}
  </Dialog>;
}

function FulfillmentPlanView({ plan, demo }: { plan: FulfillmentPlan; demo: boolean }) {
  const stale = plan.source_status === 'stale';
  const affected = plan.inventory_checks?.filter(check => check.status !== 'current') || [];
  return <section className="r-of-plan" aria-labelledby="of-plan-title">
    <header>
      <div><h3 id="of-plan-title">履约分支计划</h3><p>{plan.order.order_id} · 行 {plan.order.line_id} · {plan.order.sku} · {plan.order.quantity} 件</p></div>
      <Badge tone={stale ? 'danger' : plan.status === 'ready_for_packing' ? 'success' : 'warning'}>{stale ? stateText.stale : stateText[plan.status] || plan.status}</Badge>
    </header>
    {stale && <p className="r-of-stale" role="alert">计划仅供回查。{plan.stale_reason !== 'order_fulfillment_inventory_review_required' && `订单来源已变化（${plan.stale_reason || '请重新读取'}）。`}{affected.map(check => `${check.warehouse}（${check.status === 'future' ? '观察时间在未来' : '库存已过期'}）`).join('、')}</p>}
    <dl className="r-of-facts">
      <div><dt>原任务</dt><dd>{plan.task_link.linked ? plan.task_link.task_id : '未关联原任务'}</dd></div>
      <div><dt>计划修订时间</dt><dd>{new Date(plan.created_at).toLocaleString('zh-CN')}</dd></div>
      <div><dt>订单来源</dt><dd><code>{plan.order.source_sha256.slice(0,16)}…</code></dd></div>
      <div><dt>计划 SHA-256</dt><dd><code>{plan.sha256.slice(0,16)}…</code></dd></div>
    </dl>
    <div className="r-of-branches">
      {plan.branches.map(branch => <article key={`${branch.kind}:${branch.quantity}`}>
        <Badge tone={branch.kind === 'stock' && !stale ? 'success' : 'warning'}>{branchText[branch.kind]}</Badge>
        <strong>{branch.quantity} 件</strong>
        {branch.kind === 'stock' && <ul>{branch.allocations?.map(item=><li key={`${item.warehouse}:${item.source_ref}`}>{item.warehouse}：{item.quantity} 件<small>{item.source_ref} · {item.source_sha256.slice(0,12)}…</small></li>)}</ul>}
      </article>)}
    </div>
    <section className="r-of-packages" aria-labelledby="of-packages-title">
      <h4 id="of-packages-title">包裹草稿</h4>
      <ul>{plan.packages.map(item=><li key={item.package_ref}>
        <strong>{item.package_ref}</strong><span>{item.quantity} 件</span>
        <p>{item.sources.map(source=>`${source.warehouse || branchText[source.kind]} ${source.quantity} 件`).join(' · ')}</p>
        <OrderPackageEvidence planId={plan.id} planSha256={plan.sha256} packageRef={item.package_ref} demo={demo}/>
      </li>)}</ul>
    </section>
    <p className="r-of-boundary">未预留库存、未提交采购、未创建实体包裹、未生成面单或发货。计划编号：<code>{plan.id}</code></p>
  </section>;
}
