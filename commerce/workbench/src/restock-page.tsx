import { useRef, useState } from 'react';
import { callTool, errorMessage } from './api';
import { Badge, Button, Dialog, Empty, ErrorNotice, Panel } from './ui';

type RestockResult = {
  status: string;
  reason?: string;
  missing?: string[];
  urgency?: string;
  suggested_qty?: number;
  days_of_cover?: number;
  velocity?: number;
  target_units?: number;
};
type SavedDraft = {
  payload?: { values?: Record<string, string>; origin?: 'manual' | 'example' | 'edited-example' } | null;
  revision?: number;
  saved_at?: number;
};

const FIELDS: Array<[string, string, number, number]> = [
  ['available', '当前可售库存', 0, 1e12],
  ['sold_units', '观察期销量', 0, 1e12],
  ['window_days', '销量观察天数', 1, 365],
  ['lead_time_days', '补货到货天数', 0, 365],
  ['safety_days', '安全库存天数', 0, 365],
  ['pack_size', '每箱件数', 1, 1e9],
];
const EXAMPLE: Record<string, string> = {
  available: '10',
  sold_units: '60',
  window_days: '30',
  lead_time_days: '14',
  safety_days: '7',
  pack_size: '6',
};
const PRIORITY: Record<string, string> = {
  P0: 'P0 · 预计无法覆盖到货周期',
  P1: 'P1 · 低于安全库存覆盖',
  P2: 'P2 · 当前覆盖充足',
};
const SCOPE = { module: 'operations', form: 'stock', case_id: '' };

function decimal(v: number | undefined) {
  return v == null ? '—' : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 6 }).format(v);
}

export function RestockPage({ onNavigate }: { onNavigate: (tab: string) => void }) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [origin, setOrigin] = useState<'manual' | 'example' | 'edited-example'>('manual');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<RestockResult | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [draftRev, setDraftRev] = useState<number | null>(null);
  const [draftBusy, setDraftBusy] = useState(false);
  const [restoreDialog, setRestoreDialog] = useState<{ savedAt: number; payload: { values: Record<string, string>; origin: 'manual' | 'example' | 'edited-example' }; rev: number } | null>(null);

  const calcRevRef = useRef(0);
  const formRevRef = useRef(0);
  const restoreGenRef = useRef(0);

  function updateField(key: string, val: string) {
    formRevRef.current += 1;
    calcRevRef.current += 1;
    setValues(prev => ({ ...prev, [key]: val }));
    setOrigin(prev => (prev === 'example' ? 'edited-example' : prev));
    setResult(null);
    setError('');
  }

  async function calculate() {
    const rev = ++calcRevRef.current;
    const input: Record<string, number> = {};
    for (const [key, label, min, max] of FIELDS) {
      const raw = (values[key] ?? '').trim();
      if (!raw) continue;
      const num = Number(raw);
      if (!Number.isFinite(num) || !Number.isInteger(num) || num < min || num > max) {
        setError(`请检查“${label}”：天数与件数需在 ${min} 至 ${max} 范围内且为整数。`);
        setResult(null);
        return;
      }
      input[key] = num;
    }
    setBusy(true);
    setError('');
    setResult(null);
    try {
      const res = await callTool<RestockResult>('commerce_restock_plan', { input });
      if (rev !== calcRevRef.current) return;
      setResult(res);
    } catch (e) {
      if (rev === calcRevRef.current) setError('测算失败，请检查参数或稍后重试。' + errorMessage(e));
    } finally {
      if (rev === calcRevRef.current) setBusy(false);
    }
  }

  async function saveDraft() {
    if (draftBusy) return;
    setDraftBusy(true);
    setError('');
    setNotice('');
    try {
      let expected = draftRev;
      if (expected == null) {
        const current = await callTool<SavedDraft>('commerce_form_draft_get', { scope: SCOPE });
        expected = typeof current?.revision === 'number' ? current.revision : 0;
      }
      const r = await callTool<{ revision?: number }>('commerce_form_draft_save', {
        scope: SCOPE,
        payload: { values, origin },
        expected_revision: expected,
      });
      if (typeof r.revision === 'number') setDraftRev(r.revision);
      setNotice('输入草稿已保存在本机，未提交分析或交付。');
    } catch (e) {
      const msg = errorMessage(e);
      setError(msg === 'form_draft_conflict' ? '草稿已在其它窗口更新。请先恢复最新草稿，再修改并保存；当前输入已保留。' : '保存草稿未完成：' + msg);
    } finally {
      setDraftBusy(false);
    }
  }

  async function openRestoreDraft() {
    const gen = ++restoreGenRef.current;
    const fRev = formRevRef.current;
    setError('');
    setNotice('');
    try {
      const saved = await callTool<SavedDraft>('commerce_form_draft_get', { scope: SCOPE });
      if (gen !== restoreGenRef.current || fRev !== formRevRef.current) return;
      if (!saved?.payload?.values) {
        setNotice('当前表单范围没有已保存草稿。');
        return;
      }
      if (typeof saved.revision === 'number') setDraftRev(saved.revision);
      const allowed = new Set(FIELDS.map(([k]) => k));
      const cleanValues: Record<string, string> = {};
      for (const [k, v] of Object.entries(saved.payload.values)) {
        if (!allowed.has(k) || !['string', 'number'].includes(typeof v)) throw Error('草稿字段已变化，请重新核对');
        cleanValues[k] = String(v);
      }
      const savedOrigin = saved.payload.origin && ['manual', 'example', 'edited-example'].includes(saved.payload.origin) ? saved.payload.origin : 'manual';
      setRestoreDialog({ savedAt: saved.saved_at || 0, payload: { values: cleanValues, origin: savedOrigin }, rev: fRev });
    } catch (e) {
      setError('读取草稿失败：' + errorMessage(e));
    }
  }

  function applyRestore() {
    if (!restoreDialog || restoreDialog.rev !== formRevRef.current) {
      setRestoreDialog(null);
      setError('表单已变化或恢复已取消，请重新读取草稿');
      return;
    }
    formRevRef.current += 1;
    calcRevRef.current += 1;
    setValues(restoreDialog.payload.values);
    setOrigin(restoreDialog.payload.origin);
    setResult(null);
    setError('');
    setRestoreDialog(null);
    setNotice('已恢复输入');
  }

  function exportResult() {
    if (!result) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], { type: 'application/json;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = 'commerce-stock-evidence.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  const fieldLabels = Object.fromEntries(FIELDS.map(([k, l]) => [k, l]));

  return (
    <div className="r-page">
      <div className="r-page-heading">
        <div>
          <h1>补货计划</h1>
          <p className="muted">按本次填写的参数计算，不受概览的模拟数据或店铺筛选影响。结果供审阅，不会下采购单或修改库存。</p>
        </div>
        <div className="r-actions">
          <Button onClick={() => onNavigate('live')}>平台快照补货</Button>
          <Button onClick={() => onNavigate('alerts')}>手工补录资料</Button>
          <Button onClick={() => onNavigate('operations')}>成本测算</Button>
        </div>
      </div>

      <ErrorNotice>{error}</ErrorNotice>
      {notice && <div className="adoption-notice" role="status">{notice}</div>}

      <Panel
        title="补货参数"
        action={
          <div className="r-actions">
            <Button onClick={() => void saveDraft()} disabled={draftBusy}>保存输入草稿</Button>
            <Button onClick={() => void openRestoreDraft()} disabled={draftBusy}>恢复输入草稿</Button>
          </div>
        }
      >
        <p className="muted">使用同一商品、同一库存范围的实际销量与库存。</p>
        <form
          noValidate
          onSubmit={e => { e.preventDefault(); void calculate(); }}
          onKeyDown={e => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === 'Enter') { e.preventDefault(); void calculate(); }
          }}
          className="adoption-form"
        >
          <div className="adoption-grid">
            {FIELDS.map(([key, label, min, max]) => (
              <label key={key} htmlFor={`analysis-${key}`}>
                <span>{label}</span>
                <input
                  id={`analysis-${key}`}
                  name={key}
                  type="number"
                  inputMode="numeric"
                  min={min}
                  max={max}
                  step={1}
                  placeholder="待填写"
                  value={values[key] ?? ''}
                  onChange={e => updateField(key, e.target.value)}
                />
              </label>
            ))}
          </div>
          <div className="r-actions">
            <Button primary type="submit" disabled={busy}>{busy ? '正在测算…' : '生成补货计划'}</Button>
            <Button onClick={() => { formRevRef.current += 1; calcRevRef.current += 1; setValues({ ...EXAMPLE }); setOrigin('example'); setResult(null); setError(''); }}>
              填入演示样例
            </Button>
            <Button onClick={() => { formRevRef.current += 1; calcRevRef.current += 1; setValues({}); setOrigin('manual'); setResult(null); setError(''); }}>
              清空
            </Button>
          </div>
          <p className="muted">
            {origin === 'example'
              ? '当前为演示样例，请替换为实际参数。'
              : origin === 'edited-example'
                ? '当前参数由演示样例修改，请核对每一项。'
                : '需要保留参数时，可保存输入草稿。'}
          </p>
        </form>
      </Panel>

      <Panel title="补货建议" action={result && result.status !== 'HOLD' ? <Button onClick={exportResult}>导出测算依据</Button> : undefined}>
        {busy ? (
          <Empty>正在测算…</Empty>
        ) : !result ? (
          <Empty>尚未生成补货建议。</Empty>
        ) : result.status === 'HOLD' ? (
          <div className="alert" role="status">
            <strong>待补数据</strong>
            <p>
              {result.reason === 'no_demand_observed'
                ? '观察期内没有销量，暂不能据此推算补货量。请补充有代表性的销量窗口，再重新测算。'
                : `请补全：${(result.missing || []).map(k => fieldLabels[k] || k).join('、')}。`}
            </p>
          </div>
        ) : (
          <div className="adoption-form">
            <p className="muted">
              输入来源：{origin === 'example' ? '演示样例（非真实业务数据）' : origin === 'edited-example' ? '演示样例经手动修改，请核对全部参数' : '本次手动填写'} · 测算草稿
            </p>
            <div>
              <Badge tone={result.urgency === 'P0' ? 'warning' : 'blue'}>{PRIORITY[result.urgency || ''] || result.urgency}</Badge>
            </div>
            <div className="r-actions">
              <Badge tone="blue">建议补货量：{decimal(result.suggested_qty)} 件</Badge>
              <Badge>库存覆盖：{decimal(result.days_of_cover)} 天</Badge>
              <Badge>日均销量：{decimal(result.velocity)} 件</Badge>
            </div>
            <p>目标库存：<strong>{decimal(result.target_units)} 件</strong>；补货数量已向上取整到整箱。</p>
            <p className="muted">按输入的销量窗口推算，不保证未来需求。当前可售库存不含在途到货，请先核实在途、缺货和促销影响，再据此安排补货。</p>
          </div>
        )}
      </Panel>

      {restoreDialog && (
        <Dialog title="恢复已保存的输入" close={() => setRestoreDialog(null)}>
          <div className="adoption-form">
            <p>将替换当前测算参数中的输入。</p>
            <p className="muted">保存时间：{restoreDialog.savedAt ? new Date(restoreDialog.savedAt * 1000).toLocaleString() : '未知'}</p>
            <div className="r-actions">
              <Button primary onClick={applyRestore}>恢复这些输入</Button>
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}
