import { useCallback, useEffect, useRef, useState } from 'react';
import { callTool, errorMessage } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';

type BuiltinTool = string | { name: string; effect?: string };
type Capabilities = { safe_builtins?: BuiltinTool[]; templates?: ExtensionDef[] };
type ModelOption = { id: string; label: string; selectable?: boolean };
type StepDef = { id: string; uses?: { builtin?: string; extension_id?: string; version?: number }; input?: Record<string, unknown>; when?: Record<string, unknown> };
type ExtensionDef = {
  id?: string;
  kind: 'skill' | 'plugin' | 'agent' | 'workflow';
  name: string;
  description?: string;
  spec: {
    steps?: StepDef[];
    output?: Record<string, unknown>;
    transport?: string;
    effect?: string;
    tool?: string;
    endpoint?: string;
    method?: string;
    model_id?: string;
    max_turns?: number;
    instructions?: string;
    tools?: string[];
  };
  input_schema?: Record<string, unknown>;
  output_schema?: Record<string, unknown>;
};
type ExtensionEntry = {
  id: string;
  kind: 'skill' | 'plugin' | 'agent' | 'workflow';
  name: string;
  version: number;
  enabled: boolean;
  test_status: string;
  test_verification?: string;
  definition: ExtensionDef;
  history?: Array<{ version: number }>;
};
type PackagePreview = {
  can_import: boolean;
  package_sha256: string;
  definition: ExtensionDef;
  effects?: string[];
  license: { status: string; id: string };
  dependency_pins?: Record<string, number>;
  missing_dependencies?: Array<{ id: string; version?: number }>;
  disabled_dependencies?: Array<{ id: string; version?: number }>;
  endpoints?: Array<{ method?: string; endpoint: string }>;
  model_routes?: string[];
  builtins?: string[];
  warnings?: string[];
};
type RunStep = { id?: string; step_id?: string; status?: string; output?: unknown; result?: unknown };
type RunApproval = { capability?: string; step_id: string; input_sha256: string; input?: unknown };
type RunEntry = {
  id: string;
  task_id?: string;
  extension_id?: string;
  name?: string;
  version?: number;
  extension_version?: number;
  status: string;
  test?: boolean;
  test_mode?: string | null;
  error?: string | null;
  scope?: unknown;
  steps?: RunStep[];
  approval?: RunApproval;
  pending_approval?: RunApproval;
  output?: Record<string, unknown>;
  result?: Record<string, unknown>;
};
type ScheduleEntry = {
  id: string;
  name?: string;
  extension_id: string;
  revision: number;
  trigger: string;
  interval_seconds?: number;
  condition?: Record<string, unknown>;
  after_extension_id?: string;
  enabled: boolean;
  input: Record<string, unknown>;
  scope: Record<string, unknown>;
  budget: { max_seconds: number; max_model_calls: number; max_steps: number; allow_model_calls: boolean };
};

const KINDS: Record<'skill' | 'plugin' | 'agent' | 'workflow', string> = {
  skill: '我的技能',
  plugin: '插件',
  agent: 'Agent',
  workflow: '工作流',
};
const STATUSES: Record<string, string> = {
  queued: '已排队',
  running: '运行中',
  waiting: '等待结果',
  awaiting_approval: '等待批准',
  awaiting_input: '等待补充',
  completed: '已完成',
  succeeded: '已完成',
  failed: '失败',
  unknown: '结果未知',
  cancelled: '已取消',
  interrupted: '已中断',
  paused: '已暂停',
  budget_exceeded: '达到预算限制',
  validation_only: '结构检查完成',
  not_executed: '未执行',
};
const EXT_ERRORS: Record<string, string> = {
  extension_cannot_resume: '当前任务不能安全恢复。请核对原回执后新建任务。',
  extension_budget_exhausted: '已达到本次执行预算，检查点和已有回执已保留。',
  extension_version_conflict: '定义已有新版本，当前输入已保留。请重新读取并核对。',
  extension_not_enabled: '请先测试并启用当前版本。',
  extension_test_required: '请先完成当前版本的测试。',
  extension_run_unknown: '原操作结果未知，请先核对远程回执。',
  extension_schema_invalid: '定义或输入不符合当前能力契约，请核对字段和映射。',
  extension_package_not_importable: '包存在缺失依赖或依赖循环，当前不能导入。',
  extension_package_preview_changed: '预览后包内容或依赖版本已变化，请重新预览。',
};
const PREVIEW_WARNINGS: Record<string, string> = {
  missing_dependencies: '依赖缺失或版本不可用',
  disabled_dependencies: '依赖当前停用',
  dependency_cycle: '依赖循环',
  external_write_requires_per_run_approval: '对外执行需要逐次批准',
  model_route_required: '需要核对模型路线',
  license_unreviewed: '许可已声明或未声明，仍需人工审阅',
};
const EFFECT_LABELS: Record<string, string> = { read: '只读', external_write: '对外执行' };
const PRE_STYLE = { overflowX: 'auto' as const, maxWidth: '100%', whiteSpace: 'pre-wrap' as const, wordBreak: 'break-word' as const };

function clone<T>(x: T): T {
  return JSON.parse(JSON.stringify(x));
}
function fmtJson(v: unknown) {
  return JSON.stringify(v ?? {}, null, 2);
}
function parseJsonObj(value: string, label: string): Record<string, unknown> {
  try {
    const r = JSON.parse(value || '{}');
    if (!r || typeof r !== 'object' || Array.isArray(r)) throw Error();
    return r as Record<string, unknown>;
  } catch {
    throw Error(label + '须为JSON对象');
  }
}
function extError(err: unknown) {
  const m = errorMessage(err);
  if (m.startsWith('包格式') || m.includes('JSON')) return m;
  return EXT_ERRORS[m] || '本次操作未完成，请核对定义、权限、依赖与当前版本后重试。';
}
function parsePackageDoc(value: Record<string, unknown>, filename: string) {
  const wrapped = value?.schema === 'commerce-extension-package-v1';
  if (wrapped && (!value.definition || typeof value.definition !== 'object' || Array.isArray(value.definition))) {
    throw Error('包格式须在 definition 中提供扩展定义');
  }
  const def = clone((wrapped ? value.definition : value) as Record<string, unknown>);
  delete def.id;
  const declared = wrapped && value.provenance && typeof value.provenance === 'object' ? (value.provenance as Record<string, unknown>) : {};
  const provenance: Record<string, unknown> = { source: 'user_file', label: filename };
  for (const key of ['license', 'license_url', 'license_sha256']) {
    if (declared[key]) provenance[key] = declared[key];
  }
  return { definition: def, provenance };
}

export function SkillsPage({
  requestedRunId,
  onRunOpened,
}: {
  requestedRunId?: string;
  onRunOpened?: () => void;
}) {
  const [tab, setTab] = useState<'skill' | 'plugin' | 'agent' | 'workflow' | 'schedules' | 'runs'>('skill');
  const [cap, setCap] = useState<Capabilities | null>(null);
  const [items, setItems] = useState<ExtensionEntry[]>([]);
  const [runs, setRuns] = useState<RunEntry[]>([]);
  const [schedules, setSchedules] = useState<ScheduleEntry[]>([]);
  const [models, setModels] = useState<ModelOption[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [selected, setSelected] = useState<ExtensionEntry | null>(null);
  const [editor, setEditor] = useState<ExtensionDef | null>(null);
  const [stepInputs, setStepInputs] = useState<Record<string, string>>({});
  const [outputText, setOutputText] = useState('{}');
  const [inputSchemaText, setInputSchemaText] = useState('{"type":"object"}');
  const [outputSchemaText, setOutputSchemaText] = useState('{"type":"object"}');
  const [advanced, setAdvanced] = useState(false);
  const [rawJson, setRawJson] = useState('');

  const [packagePreview, setPackagePreview] = useState<PackagePreview | null>(null);
  const [packageDoc, setPackageDoc] = useState('');
  const [packageProv, setPackageProv] = useState<Record<string, unknown> | null>(null);

  const [runInput, setRunInput] = useState('{}');
  const [scopeText, setScopeText] = useState('{}');
  const [seconds, setSeconds] = useState('300');
  const [calls, setCalls] = useState('8');
  const [steps, setSteps] = useState('32');
  const [allowModels, setAllowModels] = useState(false);
  const [rollbackVer, setRollbackVer] = useState('');

  const [run, setRun] = useState<RunEntry | null>(null);
  const [scheduleEdit, setScheduleEdit] = useState<Partial<ScheduleEntry> | null>(null);
  const [scheduleName, setScheduleName] = useState('');
  const [trigger, setTrigger] = useState('interval');
  const [interval, setIntervalVal] = useState('3600');
  const [conditionText, setConditionText] = useState('');
  const [afterId, setAfterId] = useState('');

  const [aiGoal, setAiGoal] = useState('');
  const [aiModel, setAiModel] = useState('project-default');

  const epochRef = useRef(0);
  const entryRevRef = useRef(0);
  const watchedIdRef = useRef<string | null>(null);
  const pollTimerRef = useRef<number | null>(null);
  const selectedRef = useRef<ExtensionEntry | null>(null);
  selectedRef.current = selected;
  const importInputRef = useRef<HTMLInputElement>(null);

  const clearPoll = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    watchedIdRef.current = null;
  }, []);

  const refreshList = useCallback(async () => {
    const [it, rn, sc] = await Promise.all([
      callTool<{ items?: ExtensionEntry[] }>('commerce_extension_list', {}),
      callTool<{ runs?: RunEntry[] }>('commerce_extension_run_list', {}),
      callTool<{ schedules?: ScheduleEntry[] }>('commerce_extension_schedule_list', {}),
    ]);
    const nextItems = it.items || [];
    setItems(nextItems);
    setRuns(rn.runs || []);
    setSchedules(sc.schedules || []);
    const curSel = selectedRef.current;
    if (curSel) {
      const updated = nextItems.find(x => x.id === curSel.id);
      if (updated && updated.version === curSel.version) {
        selectedRef.current = updated;
        setSelected(updated);
      }
    }
  }, []);

  const enter = useCallback(async () => {
    const epoch = ++epochRef.current;
    clearPoll();
    setLoading(true);
    setError('');
    try {
      const [c, it, rn, sc, md] = await Promise.all([
        callTool<Capabilities>('commerce_extension_capabilities', {}),
        callTool<{ items?: ExtensionEntry[] }>('commerce_extension_list', {}),
        callTool<{ runs?: RunEntry[] }>('commerce_extension_run_list', {}),
        callTool<{ schedules?: ScheduleEntry[] }>('commerce_extension_schedule_list', {}),
        callTool<{ models?: ModelOption[] }>('commerce_model_list', {}),
      ]);
      if (epoch !== epochRef.current) return;
      setCap(c);
      setItems(it.items || []);
      setRuns(rn.runs || []);
      setSchedules(sc.schedules || []);
      setModels(md.models || []);
    } catch {
      if (epoch === epochRef.current) setError('自建能力暂不可读，请重新读取。');
    } finally {
      if (epoch === epochRef.current) setLoading(false);
    }
  }, [clearPoll]);

  const watch = useCallback(async (id: string) => {
    clearPoll();
    watchedIdRef.current = id;
    const epoch = epochRef.current;
    try {
      const r = await callTool<RunEntry>('commerce_extension_run_get', { run_id: id });
      if (epoch !== epochRef.current || watchedIdRef.current !== id) return;
      setRun(r);
      if (['queued', 'running', 'waiting'].includes(r.status)) {
        pollTimerRef.current = window.setTimeout(() => {
          pollTimerRef.current = null;
          void watch(id);
        }, 900);
      } else {
        await refreshList();
      }
    } catch (err) {
      if (epoch === epochRef.current && watchedIdRef.current === id) setError(extError(err));
    }
  }, [clearPoll, refreshList]);

  useEffect(() => {
    void enter();
    return () => {
      epochRef.current += 1;
      clearPoll();
    };
  }, [enter, clearPoll]);

  useEffect(() => {
    if (!requestedRunId) return;
    setTab('runs');
    void enter().then(() => watch(requestedRunId)).finally(() => onRunOpened?.());
  }, [requestedRunId, enter, watch, onRunOpened]);

  const builtinNames = (): string[] => {
    const v = cap?.safe_builtins || [];
    return Array.isArray(v) ? v.map(x => (typeof x === 'string' ? x : x.name)) : [];
  };

  function makeTemplate(kind: 'skill' | 'plugin' | 'agent' | 'workflow'): ExtensionDef {
    const t = cap?.templates?.find(x => x.kind === kind);
    return clone(
      t || {
        kind,
        name: '',
        description: '',
        spec:
          kind === 'agent'
            ? { model_id: 'project-default', instructions: '', tools: [], max_turns: 4 }
            : kind === 'plugin'
              ? { transport: 'builtin', tool: 'commerce_runtime_status', effect: 'read' }
              : { steps: [], output: {} },
      },
    );
  }

  function hydrateEditor(entry: ExtensionEntry | null, defOverride?: ExtensionDef) {
    clearPoll();
    setRun(null);
    selectedRef.current = entry;
    setSelected(entry);
    setPackagePreview(null);
    setPackageDoc('');
    setPackageProv(null);
    const kind = tab in KINDS ? (tab as 'skill' | 'plugin' | 'agent' | 'workflow') : 'skill';
    const def = clone(defOverride || entry?.definition || makeTemplate(kind));
    setEditor(def);
    const map: Record<string, string> = {};
    (def.spec?.steps || []).forEach((st, i) => {
      map[`${i}.input`] = fmtJson(st.input || {});
      map[`${i}.when`] = st.when ? fmtJson(st.when) : '';
    });
    setStepInputs(map);
    setOutputText(fmtJson(def.spec?.output || {}));
    setInputSchemaText(fmtJson(def.input_schema || { type: 'object' }));
    setOutputSchemaText(fmtJson(def.output_schema || { type: 'object' }));
    setRawJson(fmtJson(def));
    setAdvanced(false);
    setRollbackVer('');
    setScheduleEdit(null);
    setError('');
  }

  function buildCurrentDefinition(): ExtensionDef {
    if (advanced) return parseJsonObj(rawJson, '完整定义') as unknown as ExtensionDef;
    if (!editor) throw Error('未打开编辑器');
    const def = clone(editor);
    if (!def.description?.trim()) delete def.description;
    if (def.kind === 'skill' || def.kind === 'workflow') {
      const stepsList = def.spec.steps || [];
      stepsList.forEach((st, i) => {
        const rawIn = stepInputs[`${i}.input`];
        if (rawIn !== undefined) st.input = parseJsonObj(rawIn, '步骤input');
        const rawWhen = stepInputs[`${i}.when`];
        if (rawWhen !== undefined) {
          if (!rawWhen.trim()) delete st.when;
          else st.when = parseJsonObj(rawWhen, '步骤when');
        }
      });
      def.spec.output = parseJsonObj(outputText, '输出映射');
    }
    def.input_schema = parseJsonObj(inputSchemaText, '输入Schema');
    def.output_schema = parseJsonObj(outputSchemaText, '输出Schema');
    return def;
  }

  function currentBudget() {
    return {
      max_seconds: Number(seconds),
      max_model_calls: Number(calls),
      max_steps: Number(steps),
      allow_model_calls: allowModels,
    };
  }

  async function onImportFile(file: File | undefined) {
    if (!file) return;
    setError('');
    setNotice('');
    try {
      if (file.size > 64000) throw Error('文件超过64KB');
      const { definition, provenance } = parsePackageDoc(parseJsonObj(await file.text(), '导入定义'), file.name);
      const doc = fmtJson(definition);
      setPackagePreview(null);
      setPackageDoc(doc);
      setPackageProv(provenance);
      setBusy(true);
      const preview = await callTool<PackagePreview>('commerce_extension_package_preview', { document: doc, provenance });
      setPackagePreview(preview);
      setNotice('包预览已生成；核对依赖和许可后，确认导入停用版本。');
    } catch (err) {
      setError(extError(err));
      setPackagePreview(null);
      setPackageDoc('');
      setPackageProv(null);
    } finally {
      if (importInputRef.current) importInputRef.current.value = '';
      setBusy(false);
    }
  }

  async function confirmImport() {
    if (!packagePreview || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const entry = await callTool<ExtensionEntry>('commerce_extension_import', {
        document: packageDoc,
        provenance: packageProv,
        expected_package_sha256: packagePreview.package_sha256,
      });
      setTab(entry.kind);
      hydrateEditor(entry);
      await refreshList();
      setNotice('已按预览内容导入为未启用版本。请核对依赖并完成测试。');
    } catch (err) {
      setError(extError(err));
    } finally {
      setBusy(false);
    }
  }

  async function saveDefinition() {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const def = buildCurrentDefinition();
      const args: Record<string, unknown> = { definition: def };
      if (selected) {
        def.id = selected.id;
        args.expected_version = selected.version;
      }
      const entry = await callTool<ExtensionEntry>('commerce_extension_save', args);
      setTab(entry.kind);
      hydrateEditor(entry);
      await refreshList();
      setNotice('已保存新版本，当前保持停用。请测试后启用。');
    } catch (err) {
      setError(extError(err));
    } finally {
      setBusy(false);
    }
  }

  async function openEntry(id: string, mode: 'edit' | 'prepare') {
    if (busy) return;
    const rev = ++entryRevRef.current;
    setBusy(true);
    setEditor(null);
    setError('');
    setNotice('');
    try {
      const entry = await callTool<ExtensionEntry>('commerce_extension_get', { extension_id: id });
      if (rev !== entryRevRef.current) return;
      setTab(entry.kind);
      hydrateEditor(entry);
      if (mode === 'prepare') setEditor(null);
    } catch (err) {
      if (rev === entryRevRef.current) setError(extError(err));
    } finally {
      if (rev === entryRevRef.current) setBusy(false);
    }
  }

  async function toggleEnable(entry: ExtensionEntry, enabled: boolean) {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await callTool('commerce_extension_enable', { extension_id: entry.id, expected_version: entry.version, enabled });
      await refreshList();
    } catch (err) {
      setError(extError(err));
    } finally {
      setBusy(false);
    }
  }

  async function startRun(mode: 'test' | 'run') {
    if (!selected || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const started = await callTool<RunEntry>('commerce_extension_' + mode, {
        extension_id: selected.id,
        input: parseJsonObj(runInput, '任务输入'),
        scope: parseJsonObj(scopeText, '任务范围'),
        budget: currentBudget(),
        idempotency_key: crypto.randomUUID(),
      });
      setRun(started);
      void watch(started.id);
    } catch (err) {
      setError(extError(err));
    } finally {
      setBusy(false);
    }
  }

  async function cancelCurrentRun() {
    if (!run) return;
    setError('');
    try {
      const updated = await callTool<RunEntry>('commerce_extension_run_cancel', { run_id: run.id });
      setRun(updated);
      void watch(updated.id);
    } catch (err) {
      setError(extError(err));
    }
  }

  async function resumeCurrentRun() {
    if (!run || busy) return;
    setBusy(true);
    setError('');
    try {
      const updated = await callTool<RunEntry>('commerce_extension_run_resume', { run_id: run.id });
      setRun(updated);
      void watch(updated.id);
    } catch (err) {
      setError(extError(err));
    } finally {
      setBusy(false);
    }
  }

  async function decideApproval(decision: 'approve' | 'reject') {
    if (!run || busy) return;
    const approval = run.approval || run.pending_approval;
    if (!approval) return;
    setBusy(true);
    setError('');
    try {
      const updated = await callTool<RunEntry>('commerce_extension_run_approve', {
        run_id: run.id,
        step_id: approval.step_id,
        input_sha256: approval.input_sha256,
        decision,
      });
      setRun(updated);
      void watch(updated.id);
    } catch (err) {
      setError(extError(err));
    } finally {
      setBusy(false);
    }
  }

  function mutateSteps(fn: (list: StepDef[]) => void) {
    if (!editor) return;
    const next = clone(editor);
    next.spec.steps = next.spec.steps || [];
    next.spec.steps.forEach((st, i) => {
      if (stepInputs[`${i}.input`] !== undefined) {
        try { st.input = parseJsonObj(stepInputs[`${i}.input`], '步骤input'); } catch { /* keep */ }
      }
      if (stepInputs[`${i}.when`] !== undefined) {
        if (!stepInputs[`${i}.when`].trim()) delete st.when;
        else { try { st.when = parseJsonObj(stepInputs[`${i}.when`], '步骤when'); } catch { /* keep */ } }
      }
    });
    fn(next.spec.steps);
    const map: Record<string, string> = {};
    next.spec.steps.forEach((st, i) => {
      map[`${i}.input`] = fmtJson(st.input || {});
      map[`${i}.when`] = st.when ? fmtJson(st.when) : '';
    });
    setEditor(next);
    setStepInputs(map);
  }

  async function saveSchedule() {
    if (!selected || !scheduleEdit || busy) return;
    setBusy(true);
    setError('');
    try {
      const schedule: Record<string, unknown> = {
        name: scheduleName,
        extension_id: selected.id,
        trigger,
        input: parseJsonObj(runInput, '任务输入'),
        scope: parseJsonObj(scopeText, '任务范围'),
        budget: currentBudget(),
      };
      if (['interval', 'condition'].includes(trigger)) schedule.interval_seconds = Number(interval);
      if (trigger === 'condition') {
        if (afterId) schedule.after_extension_id = afterId;
        schedule.condition = parseJsonObj(conditionText || '{"op":"exists","left":{"$ref":"output"}}', '触发条件');
      }
      if (trigger === 'after_run') {
        schedule.after_extension_id = afterId;
        schedule.after_status = 'succeeded';
      }
      await callTool('commerce_extension_schedule_save', {
        schedule: { ...schedule, ...(scheduleEdit.id ? { id: scheduleEdit.id } : {}) },
        ...(scheduleEdit.id ? { expected_revision: scheduleEdit.revision } : {}),
      });
      setScheduleEdit(null);
      setTab('schedules');
      await refreshList();
    } catch (err) {
      setError(extError(err));
    } finally {
      setBusy(false);
    }
  }

  function exportDef(entry: ExtensionEntry) {
    const url = URL.createObjectURL(new Blob([fmtJson(entry.definition)], { type: 'application/json' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `${entry.kind || 'capability'}-v${entry.version}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const useOptions = [
    { value: '', label: '选择调用能力' },
    ...builtinNames().map(n => ({ value: 'builtin:' + n, label: n })),
    ...items.filter(x => x.id !== selected?.id).map(x => ({ value: `extension:${x.id}:${x.version}`, label: `${x.name} · v${x.version}${x.enabled ? '' : ' · 待启用'}` })),
  ];
  const isCatalogTab = tab === 'skill' || tab === 'plugin' || tab === 'agent' || tab === 'workflow';
  const catalogRows = isCatalogTab ? items.filter(x => x.kind === tab) : [];
  const approval = run?.approval || run?.pending_approval;
  const runOutput = run?.output ?? run?.result;

  return (
    <div className="r-page">
      <div className="r-page-heading">
        <div>
          <h1>能力库</h1>
          <p className="muted">声明式技能、插件、Agent 与工作流定义；版本保存、测试与启用严格分离。</p>
        </div>
        <nav className="r-actions" aria-label="能力库来源">
          <Button primary aria-pressed="true" onClick={() => void enter()}>我的能力与自动化</Button>
        </nav>
      </div>

      <section className="extension-workspace adoption-form" aria-label="自建能力与自动化" aria-busy={loading || busy}>
        <nav className="r-actions" aria-label="能力类型">
          {([
            ['skill', '我的技能'],
            ['plugin', '插件'],
            ['agent', 'Agent'],
            ['workflow', '工作流'],
            ['schedules', '自动计划'],
            ['runs', '运行记录'],
          ] as const).map(([k, label]) => (
            <Button key={k} primary={tab === k} aria-pressed={tab === k} onClick={() => { setTab(k); setError(''); setNotice(''); }}>
              {label}
            </Button>
          ))}
          <Button
            onClick={async () => {
              try {
                const r = await callTool<{ opened?: boolean }>('commerce_capability_open_setup', {});
                setNotice(r.opened ? '已在本机浏览器打开私有接入页。' : '浏览器未确认打开，请从后台设置进入私有接入页。');
              } catch (err) {
                setError(extError(err));
              }
            }}
          >
            服务接入
          </Button>
          <Button onClick={() => void enter()} disabled={loading || busy}>重新读取</Button>
        </nav>

        <ErrorNotice>{error}</ErrorNotice>
        {notice && <div className="adoption-notice" role="status">{notice}</div>}
        {loading && <p role="status" className="muted">正在读取自建能力…</p>}

        {!cap ? (
          !error ? <Empty>正在读取能力定义与运行条件。</Empty> : null
        ) : tab === 'schedules' ? (
          <Panel title="自动计划">
            <p className="muted">从某个已启用能力的“测试与运行”中创建计划。条件触发采用上升沿，服务恢复会按已保存检查点处理。</p>
            {schedules.length === 0 ? (
              <Empty>尚无自动计划。</Empty>
            ) : (
              <div className="r-table-wrap">
                <table className="data-table">
                  <thead><tr><th>计划</th><th>触发</th><th>状态</th><th>操作</th></tr></thead>
                  <tbody>
                    {schedules.map(x => (
                      <tr key={x.id}>
                        <td>{x.name || x.id}</td>
                        <td>{{ manual: '手动', interval: '定时', condition: '条件', after_run: '运行后' }[x.trigger] || x.trigger}{x.interval_seconds ? ` · ${x.interval_seconds}秒` : ''}</td>
                        <td><Badge tone={x.enabled ? 'success' : 'gray'}>{x.enabled ? '已启用' : '未启用'}</Badge></td>
                        <td>
                          <div className="r-actions">
                            <Button
                              disabled={busy}
                              onClick={async () => {
                                if (busy) return;
                                const rev = ++entryRevRef.current;
                                setBusy(true);
                                setError('');
                                setNotice('');
                                try {
                                  const entry = await callTool<ExtensionEntry>('commerce_extension_get', { extension_id: x.extension_id });
                                  if (rev !== entryRevRef.current) return;
                                  hydrateEditor(entry);
                                  setEditor(null);
                                  setScheduleEdit(x);
                                  setScheduleName(x.name || '');
                                  setTrigger(x.trigger);
                                  setIntervalVal(String(x.interval_seconds || 3600));
                                  setConditionText(x.condition ? fmtJson(x.condition) : '');
                                  setAfterId(x.after_extension_id || '');
                                  setRunInput(fmtJson(x.input));
                                  setScopeText(fmtJson(x.scope));
                                  setSeconds(String(x.budget.max_seconds));
                                  setSteps(String(x.budget.max_steps));
                                  setCalls(String(x.budget.max_model_calls));
                                  setAllowModels(Boolean(x.budget.allow_model_calls));
                                } catch (err) {
                                  if (rev === entryRevRef.current) setError(extError(err));
                                } finally {
                                  if (rev === entryRevRef.current) setBusy(false);
                                }
                              }}
                            >
                              编辑
                            </Button>
                            <Button
                              disabled={busy}
                              onClick={async () => {
                                setBusy(true);
                                try {
                                  await callTool('commerce_extension_schedule_enable', { schedule_id: x.id, expected_revision: x.revision, enabled: !x.enabled });
                                  await refreshList();
                                } catch (err) {
                                  setError(extError(err));
                                } finally {
                                  setBusy(false);
                                }
                              }}
                            >
                              {x.enabled ? '停用' : '启用'}
                            </Button>
                            {x.trigger === 'manual' && (
                              <Button
                                disabled={busy || !x.enabled}
                                onClick={async () => {
                                  setBusy(true);
                                  try {
                                    const r = await callTool<RunEntry>('commerce_extension_schedule_run', { schedule_id: x.id, expected_revision: x.revision, idempotency_key: crypto.randomUUID() });
                                    setRun(r);
                                    setTab('runs');
                                    void watch(r.id);
                                  } catch (err) {
                                    setError(extError(err));
                                  } finally {
                                    setBusy(false);
                                  }
                                }}
                              >
                                运行此计划
                              </Button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        ) : tab === 'runs' ? (
          <Panel title="运行记录">
            {runs.length === 0 ? (
              <Empty>尚无运行记录。</Empty>
            ) : (
              <div className="r-table-wrap">
                <table className="data-table">
                  <thead><tr><th>任务</th><th>版本</th><th>状态</th><th>操作</th></tr></thead>
                  <tbody>
                    {runs.map(r => (
                      <tr key={r.id}>
                        <td>{r.name || r.extension_id || r.id}</td>
                        <td>v{r.version || r.extension_version || ''}</td>
                        <td>{STATUSES[r.status] || r.status}</td>
                        <td><Button onClick={() => void watch(r.id)}>查看执行过程</Button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        ) : (
          <>
            <Panel
              title={KINDS[tab]}
              action={
                <div className="r-actions">
                  <Button primary onClick={() => hydrateEditor(null)} disabled={busy}>新建{tab === 'skill' ? '技能' : KINDS[tab]}</Button>
                  <Button onClick={() => importInputRef.current?.click()} disabled={busy}>导入 JSON</Button>
                  <input
                    id="extension-import-file"
                    ref={importInputRef}
                    type="file"
                    accept="application/json,.json"
                    hidden
                    aria-label="导入扩展 JSON 文件"
                    onChange={e => void onImportFile(e.target.files?.[0])}
                  />
                </div>
              }
            >
              {catalogRows.length === 0 ? (
                <Empty>尚无自建{tab === 'skill' ? '技能' : KINDS[tab]}。可从模板创建，也可导入已有声明式定义。</Empty>
              ) : (
                <div className="r-table-wrap">
                  <table className="data-table">
                    <thead><tr><th>名称</th><th>版本与状态</th><th>说明</th><th>操作</th></tr></thead>
                    <tbody>
                      {catalogRows.map(x => (
                        <tr key={x.id}>
                          <td><strong>{x.name}</strong></td>
                          <td>
                            v{x.version}{' '}
                            <Badge tone={x.enabled ? 'success' : 'gray'}>
                              {x.enabled ? '已启用' : x.test_status === 'passed' ? (x.test_verification === 'structure_only' ? '结构检查通过 · 待启用' : '已测试 · 待启用') : '草稿 / 待测试'}
                            </Badge>
                          </td>
                          <td>{x.definition?.description || ''}</td>
                          <td>
                            <div className="r-actions">
                              <Button onClick={() => void openEntry(x.id, 'edit')} disabled={busy}>编辑</Button>
                              <Button onClick={() => void openEntry(x.id, 'prepare')} disabled={busy}>测试与运行</Button>
                              <Button onClick={() => void toggleEnable(x, !x.enabled)} disabled={busy || (!x.enabled && x.test_status !== 'passed')}>
                                {x.enabled ? '停用' : '启用'}
                              </Button>
                              <Button onClick={() => exportDef(x)}>导出</Button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Panel>

            {packagePreview && (
              <Panel
                title="导入前包预览"
                action={<Badge tone={packagePreview.can_import ? 'success' : 'warning'}>{packagePreview.can_import ? '可导入停用版本' : '当前不可导入'}</Badge>}
              >
                <div className="adoption-form">
                  <p>
                    <strong>{packagePreview.definition.name}</strong> · {KINDS[packagePreview.definition.kind] || packagePreview.definition.kind} · 包 SHA {packagePreview.package_sha256.slice(0, 16)}…
                  </p>
                  <p>
                    动作性质：{(packagePreview.effects || []).map(x => EFFECT_LABELS[x] || x).join(' / ')} · 许可状态：
                    {packagePreview.license.status === 'declared_unreviewed' ? '许可已声明 · 待人工审阅' : '许可来源未声明'}
                    {packagePreview.license.id !== 'unknown' ? ` · ${packagePreview.license.id}` : ''}
                  </p>
                  {packagePreview.builtins && packagePreview.builtins.length > 0 && <p>受控工具：{packagePreview.builtins.join('、')}</p>}
                  {packagePreview.endpoints && packagePreview.endpoints.length > 0 && (
                    <p>HTTP 接入：{packagePreview.endpoints.map(x => `${x.method || ''} ${x.endpoint}`).join('；')}</p>
                  )}
                  {packagePreview.model_routes && packagePreview.model_routes.length > 0 && <p>模型路线：{packagePreview.model_routes.join('、')}</p>}
                  {packagePreview.warnings && packagePreview.warnings.length > 0 && (
                    <div className="alert" role="status">需要核对：{packagePreview.warnings.map(x => PREVIEW_WARNINGS[x] || x).join('；')}</div>
                  )}
                  <p className="muted">导入只创建停用版本；测试、配置认证和启用仍需分别执行。不支持任意代码。</p>
                  <div className="r-actions">
                    <Button primary onClick={() => void confirmImport()} disabled={busy || !packagePreview.can_import}>确认导入停用版本</Button>
                    <Button onClick={() => { setPackagePreview(null); setPackageDoc(''); setPackageProv(null); }}>取消导入</Button>
                  </div>
                </div>
              </Panel>
            )}

            {editor && (
              <Panel title={selected ? `编辑 ${selected.name}` : `新建${KINDS[editor.kind] || '能力'}`}>
                <form
                  id="extension-editor-form"
                  className="adoption-form"
                  onSubmit={e => { e.preventDefault(); void saveDefinition(); }}
                  onKeyDown={e => {
                    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                    if (e.key === 'Enter' && (e.target as HTMLElement).tagName === 'INPUT') {
                      e.preventDefault();
                      void saveDefinition();
                    }
                  }}
                >
                  <div className="adoption-grid">
                    <div>
                      <label htmlFor="ext-name">名称</label>
                      <input id="ext-name" required maxLength={120} value={editor.name} onChange={e => setEditor(prev => (prev ? { ...prev, name: e.target.value } : null))} />
                    </div>
                    <div>
                      <label htmlFor="ext-desc">说明</label>
                      <input id="ext-desc" maxLength={1200} value={editor.description || ''} onChange={e => setEditor(prev => (prev ? { ...prev, description: e.target.value } : null))} />
                    </div>
                  </div>

                  {(editor.kind === 'skill' || editor.kind === 'workflow') && (
                    <div className="adoption-form">
                      {(editor.spec.steps || []).map((st, i) => {
                        const usesVal = st.uses?.builtin ? `builtin:${st.uses.builtin}` : st.uses?.extension_id ? `extension:${st.uses.extension_id}:${st.uses.version || ''}` : '';
                        return (
                          <div key={i} className="adoption-item">
                            <div className="r-actions">
                              <strong>步骤 {i + 1}</strong>
                              <Button disabled={busy || i === 0} onClick={() => mutateSteps(arr => { [arr[i], arr[i - 1]] = [arr[i - 1], arr[i]]; })}>上移</Button>
                              <Button disabled={busy || i === (editor.spec.steps || []).length - 1} onClick={() => mutateSteps(arr => { [arr[i], arr[i + 1]] = [arr[i + 1], arr[i]]; })}>下移</Button>
                              <Button disabled={busy} onClick={() => mutateSteps(arr => { arr.splice(i, 1); })}>移除</Button>
                            </div>
                            <div className="adoption-grid">
                              <label>
                                <span>步骤标识</span>
                                <input
                                  maxLength={60}
                                  value={st.id}
                                  onChange={e => setEditor(prev => {
                                    if (!prev) return null;
                                    const n = clone(prev);
                                    if (n.spec.steps?.[i]) n.spec.steps[i].id = e.target.value;
                                    return n;
                                  })}
                                />
                              </label>
                              <label>
                                <span>调用的能力</span>
                                <select
                                  value={usesVal}
                                  onChange={e => {
                                    const parts = e.target.value.split(':');
                                    setEditor(prev => {
                                      if (!prev) return null;
                                      const n = clone(prev);
                                      if (n.spec.steps?.[i]) {
                                        n.spec.steps[i].uses = parts[0] === 'builtin' ? { builtin: parts[1] } : { extension_id: parts[1], ...(parts[2] ? { version: Number(parts[2]) } : {}) };
                                      }
                                      return n;
                                    });
                                  }}
                                >
                                  {useOptions.map(opt => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
                                </select>
                              </label>
                            </div>
                            <label>
                              <span>输入及上一步结果映射</span>
                              <textarea rows={3} spellCheck={false} value={stepInputs[`${i}.input`] ?? fmtJson(st.input || {})} onChange={e => setStepInputs(prev => ({ ...prev, [`${i}.input`]: e.target.value }))} />
                            </label>
                            <label>
                              <span>执行条件（可选 JSON）</span>
                              <textarea rows={2} spellCheck={false} value={stepInputs[`${i}.when`] ?? (st.when ? fmtJson(st.when) : '')} onChange={e => setStepInputs(prev => ({ ...prev, [`${i}.when`]: e.target.value }))} />
                            </label>
                          </div>
                        );
                      })}
                      <div>
                        <Button onClick={() => mutateSteps(arr => { arr.push({ id: `step_${arr.length + 1}`, uses: { builtin: 'commerce_runtime_status' }, input: {} }); })}>
                          添加步骤
                        </Button>
                      </div>
                      <p className="muted">输入引用示例：{`{"$ref":"input.product"}`}；上一步结果：{`{"$ref":"steps.status"}`}。步骤顺序与条件由服务端校验。</p>
                      <label>
                        <span>工作流输出映射</span>
                        <textarea data-extension-field="output" rows={3} spellCheck={false} value={outputText} onChange={e => setOutputText(e.target.value)} />
                      </label>
                    </div>
                  )}

                  {editor.kind === 'plugin' && (
                    <div className="adoption-grid">
                      <label>
                        <span>接入类型</span>
                        <select
                          value={editor.spec.transport || 'builtin'}
                          onChange={e => {
                            const nextT = e.target.value;
                            setEditor(prev => {
                              if (!prev) return null;
                              const n = clone(prev);
                              n.spec.transport = nextT;
                              if (nextT === 'builtin') {
                                delete n.spec.endpoint;
                                delete n.spec.method;
                                if (!builtinNames().includes(n.spec.tool || '')) n.spec.tool = 'commerce_runtime_status';
                              }
                              return n;
                            });
                          }}
                        >
                          <option value="builtin">现有受控工具</option>
                          <option value="http">HTTP JSON 服务</option>
                          <option value="mcp_http">MCP HTTP 工具</option>
                        </select>
                      </label>
                      <label>
                        <span>动作性质</span>
                        <select value={editor.spec.effect || 'read'} onChange={e => setEditor(prev => (prev ? { ...prev, spec: { ...prev.spec, effect: e.target.value } } : null))}>
                          <option value="read">只读 / 查询</option>
                          <option value="external_write">对外执行 · 需要批准</option>
                        </select>
                      </label>
                      {editor.spec.transport === 'builtin' ? (
                        <label>
                          <span>受控工具</span>
                          <select value={editor.spec.tool || ''} onChange={e => setEditor(prev => (prev ? { ...prev, spec: { ...prev.spec, tool: e.target.value } } : null))}>
                            {builtinNames().map(n => <option key={n} value={n}>{n}</option>)}
                          </select>
                        </label>
                      ) : (
                        <>
                          <label>
                            <span>固定服务地址</span>
                            <input maxLength={1000} value={editor.spec.endpoint || ''} onChange={e => setEditor(prev => (prev ? { ...prev, spec: { ...prev.spec, endpoint: e.target.value } } : null))} />
                          </label>
                          <label>
                            <span>插件工具标识</span>
                            <input maxLength={160} value={editor.spec.tool || ''} onChange={e => setEditor(prev => (prev ? { ...prev, spec: { ...prev.spec, tool: e.target.value } } : null))} />
                          </label>
                          {editor.spec.transport === 'http' && (
                            <label>
                              <span>请求方法</span>
                              <select value={editor.spec.method || 'GET'} onChange={e => setEditor(prev => (prev ? { ...prev, spec: { ...prev.spec, method: e.target.value } } : null))}>
                                <option value="GET">GET · 查询</option>
                                <option value="POST">POST · 执行</option>
                              </select>
                            </label>
                          )}
                        </>
                      )}
                    </div>
                  )}

                  {editor.kind === 'agent' && (
                    <div className="adoption-form">
                      <div className="adoption-grid">
                        <label>
                          <span>通用模型</span>
                          <select value={editor.spec.model_id || 'project-default'} onChange={e => setEditor(prev => (prev ? { ...prev, spec: { ...prev.spec, model_id: e.target.value } } : null))}>
                            {models.map(m => <option key={m.id} value={m.id}>{m.label + (m.selectable ? '' : ' · 待就绪')}</option>)}
                          </select>
                        </label>
                        <label>
                          <span>最多思考轮数</span>
                          <input type="number" min={1} max={20} value={String(editor.spec.max_turns ?? 4)} onChange={e => setEditor(prev => (prev ? { ...prev, spec: { ...prev.spec, max_turns: Number(e.target.value) } } : null))} />
                        </label>
                      </div>
                      <label>
                        <span>职责与指令</span>
                        <textarea rows={5} value={editor.spec.instructions || ''} onChange={e => setEditor(prev => (prev ? { ...prev, spec: { ...prev.spec, instructions: e.target.value } } : null))} />
                      </label>
                      <fieldset>
                        <legend>可使用的技能与插件</legend>
                        {items.filter(x => x.kind === 'skill' || x.kind === 'plugin').map(x => (
                          <label key={x.id} className="adoption-check">
                            <input
                              type="checkbox"
                              checked={(editor.spec.tools || []).includes(x.id)}
                              onChange={e => setEditor(prev => {
                                if (!prev) return null;
                                const list = prev.spec.tools || [];
                                const nextTools = e.target.checked ? [...new Set([...list, x.id])] : list.filter(t => t !== x.id);
                                return { ...prev, spec: { ...prev.spec, tools: nextTools } };
                              })}
                            />
                            <span>{x.name} · v{x.version}</span>
                          </label>
                        ))}
                      </fieldset>
                    </div>
                  )}

                  <details>
                    <summary>输入与输出契约</summary>
                    <label><span>输入 JSON Schema</span><textarea rows={3} spellCheck={false} value={inputSchemaText} onChange={e => setInputSchemaText(e.target.value)} /></label>
                    <label><span>输出 JSON Schema</span><textarea rows={3} spellCheck={false} value={outputSchemaText} onChange={e => setOutputSchemaText(e.target.value)} /></label>
                  </details>

                  <div className="r-actions">
                    <Button primary type="submit" disabled={busy}>{selected ? '保存新版本' : '保存草稿'}</Button>
                    <Button
                      onClick={() => {
                        try {
                          if (!advanced) setRawJson(fmtJson(buildCurrentDefinition()));
                          else hydrateEditor(selected, parseJsonObj(rawJson, '完整定义') as unknown as ExtensionDef);
                          setAdvanced(v => !v);
                        } catch (err) {
                          setError(extError(err));
                        }
                      }}
                    >
                      {advanced ? '收起完整定义' : '编辑完整 JSON'}
                    </Button>
                    <Button onClick={() => setEditor(null)}>取消编辑</Button>
                  </div>
                  {advanced && (
                    <label>
                      <span>完整定义 JSON</span>
                      <textarea rows={12} spellCheck={false} value={rawJson} onChange={e => setRawJson(e.target.value)} />
                    </label>
                  )}
                </form>
              </Panel>
            )}

            {selected && (
              <Panel title={`测试与运行 · ${selected.name}`}>
                <div className="adoption-form">
                  {selected.test_verification === 'structure_only' && (
                    <div className="alert" role="status">此版本只完成结构检查，模型和外部动作尚未实际执行。</div>
                  )}
                  <p>当前版本 v{selected.version} · {selected.enabled ? '已启用' : '未启用'}。测试中的模型调用和对外写入只做结构检查。</p>
                  <label><span>任务输入</span><textarea rows={4} spellCheck={false} value={runInput} onChange={e => setRunInput(e.target.value)} /></label>
                  <label><span>商品 / 项目范围</span><textarea rows={2} spellCheck={false} value={scopeText} onChange={e => setScopeText(e.target.value)} /></label>
                  <div className="adoption-grid">
                    <div><label htmlFor="ext-max-sec">最长运行秒数</label><input id="ext-max-sec" type="number" min={1} max={86400} value={seconds} onChange={e => setSeconds(e.target.value)} /></div>
                    <div><label htmlFor="ext-max-calls">最多模型调用次数</label><input id="ext-max-calls" type="number" min={0} max={20} value={calls} onChange={e => setCalls(e.target.value)} /></div>
                    <div><label htmlFor="ext-max-steps">最多步骤数</label><input id="ext-max-steps" type="number" min={1} max={100} value={steps} onChange={e => setSteps(e.target.value)} /></div>
                  </div>
                  <label className="adoption-check">
                    <input type="checkbox" checked={allowModels} onChange={e => setAllowModels(e.target.checked)} />
                    <span>允许本次或该计划在上述预算内调用所选模型</span>
                  </label>
                  <div className="r-actions">
                    <Button primary onClick={() => void startRun('test')} disabled={busy}>执行只读测试</Button>
                    <Button onClick={() => void startRun('run')} disabled={busy || !selected.enabled}>运行当前版本</Button>
                    <Button onClick={() => { setScheduleEdit({}); setScheduleName(`${selected.name}自动任务`); }} disabled={busy || !selected.enabled}>配置自动计划</Button>
                    <Button
                      disabled={busy || selected.kind !== 'plugin'}
                      onClick={async () => {
                        if (busy) return;
                        setBusy(true);
                        setError('');
                        try {
                          const r = await callTool<{ opened?: boolean }>('commerce_capability_open_setup', {});
                          setNotice(r.opened ? '已在本机浏览器打开私有接入页。' : '浏览器未确认打开，请从后台设置进入私有接入页。');
                        } catch (err) {
                          setError(extError(err));
                        } finally {
                          setBusy(false);
                        }
                      }}
                    >
                      配置插件认证
                    </Button>
                  </div>
                  {selected.history && selected.history.length > 1 && (
                    <details>
                      <summary>历史版本与回退</summary>
                      <div className="r-actions" style={{ marginTop: 8 }}>
                        <select aria-label="历史版本" value={rollbackVer} onChange={e => setRollbackVer(e.target.value)}>
                          <option value="">选择历史版本</option>
                          {selected.history.filter(h => h.version !== selected.version).map(h => <option key={h.version} value={String(h.version)}>v{h.version}</option>)}
                        </select>
                        <Button
                          disabled={busy || !rollbackVer}
                          onClick={async () => {
                            setBusy(true);
                            try {
                              const entry = await callTool<ExtensionEntry>('commerce_extension_rollback', { extension_id: selected.id, expected_version: selected.version, target_version: Number(rollbackVer) });
                              hydrateEditor(entry);
                              await refreshList();
                            } catch (err) {
                              setError(extError(err));
                            } finally {
                              setBusy(false);
                            }
                          }}
                        >
                          复制历史版本为新草稿
                        </Button>
                      </div>
                    </details>
                  )}
                </div>
              </Panel>
            )}

            <details className="card r-panel">
              <summary>让 AI 辅助草拟{KINDS[tab]}</summary>
              <div className="adoption-form" style={{ marginTop: 8 }}>
                <p className="muted">提交需求给选定模型生成定义草稿，结果需要你保存、测试和启用。</p>
                <label><span>希望重复完成什么工作</span><textarea rows={3} value={aiGoal} onChange={e => setAiGoal(e.target.value)} /></label>
                <label>
                  <span>用于草拟的模型</span>
                  <select value={aiModel} onChange={e => setAiModel(e.target.value)}>
                    {models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
                  </select>
                </label>
                <Button
                  disabled={busy || !aiGoal.trim()}
                  onClick={async () => {
                    setBusy(true);
                    setError('');
                    try {
                      const r = await callTool<RunEntry>('commerce_extension_assist', { kind: tab, instructions: aiGoal, model_id: aiModel, budget: currentBudget(), idempotency_key: crypto.randomUUID() });
                      setRun(r);
                      void watch(r.id);
                    } catch (err) {
                      setError(extError(err));
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  请求 AI 草稿
                </Button>
              </div>
            </details>
          </>
        )}

        {scheduleEdit && (
          <Panel title="自动任务计划">
            <div className="adoption-form">
              <label><span>计划名称</span><input maxLength={120} value={scheduleName} onChange={e => setScheduleName(e.target.value)} /></label>
              <label>
                <span>触发方式</span>
                <select value={trigger} onChange={e => setTrigger(e.target.value)}>
                  <option value="manual">手动触发</option>
                  <option value="interval">按间隔执行</option>
                  <option value="condition">条件由不满足变为满足时</option>
                  <option value="after_run">另一能力运行完成后</option>
                </select>
              </label>
              {['interval', 'condition'].includes(trigger) && (
                <label><span>检查 / 执行间隔秒数</span><input type="number" min={60} max={2592000} value={interval} onChange={e => setIntervalVal(e.target.value)} /></label>
              )}
              {trigger === 'condition' && (
                <label><span>触发条件 JSON</span><textarea rows={3} spellCheck={false} value={conditionText} onChange={e => setConditionText(e.target.value)} /></label>
              )}
              {['condition', 'after_run'].includes(trigger) && (
                <label>
                  <span>观察哪个能力的实际结果</span>
                  <select value={afterId} onChange={e => setAfterId(e.target.value)}>
                    <option value="">请选择</option>
                    {items.map(x => <option key={x.id} value={x.id}>{x.name}</option>)}
                  </select>
                </label>
              )}
              <p className="muted">保存当前输入、范围与预算。编辑后保持停用，需重新启用；运行记录保留触发依据。</p>
              <div className="r-actions">
                <Button primary onClick={() => void saveSchedule()} disabled={busy}>保存计划</Button>
                <Button onClick={() => setScheduleEdit(null)}>取消</Button>
              </div>
            </div>
          </Panel>
        )}

        {run && (
          <section className="card r-panel" aria-label="扩展任务结果">
            <header><h2>运行详情 · {STATUSES[run.status] || run.status}</h2></header>
            <p className="muted">
              任务 {run.task_id || run.id} · 定义 v{run.version || run.extension_version || ''} ·{' '}
              {run.test_mode === 'structure_only' ? '结构检查 · 未执行模型或外部动作' : run.test ? '只读测试' : '实际运行'}
            </p>
            {run.error && (
              <ErrorNotice>
                {run.error === 'extension_budget_exhausted'
                  ? '已达到本次执行预算，检查点和已有回执已保留。'
                  : run.status === 'unknown'
                    ? '远端结果尚未确认，不会自动重发。请核对原任务回执。'
                    : '本次执行已停止，请核对定义、授权与已保留结果。'}
              </ErrorNotice>
            )}
            <div className="r-table-wrap">
              <table className="data-table">
                <thead><tr><th>步骤</th><th>状态</th><th>结果</th></tr></thead>
                <tbody>
                  {(run.steps || []).map((st, idx) => (
                    <tr key={`${st.id || st.step_id || idx}`}>
                      <td>{st.id || st.step_id}</td>
                      <td>{STATUSES[st.status || ''] || st.status || ''}</td>
                      <td><pre style={PRE_STYLE}>{fmtJson(st.output ?? st.result ?? {})}</pre></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {approval && (
              <div className="adoption-item">
                <h3>需要你批准这一步</h3>
                <p>{approval.capability || approval.step_id}</p>
                <p className="muted">批准仅绑定当前运行、步骤和输入。请核对范围及模型 / 外部服务后执行。</p>
                <details open>
                  <summary>本次执行的范围与参数</summary>
                  <pre style={PRE_STYLE}>{fmtJson({ scope: run.scope, capability: approval.capability, step_id: approval.step_id, input_sha256: approval.input_sha256, input: approval.input })}</pre>
                </details>
                <div className="r-actions">
                  <Button primary onClick={() => void decideApproval('approve')} disabled={busy}>批准本步骤</Button>
                  <Button onClick={() => void decideApproval('reject')} disabled={busy}>拒绝</Button>
                </div>
              </div>
            )}
            {runOutput !== undefined && (
              <details open>
                <summary>实际结果</summary>
                <pre style={PRE_STYLE}>{fmtJson(runOutput)}</pre>
              </details>
            )}
            {(runOutput as { definition?: ExtensionDef } | undefined)?.definition && (
              <Button
                onClick={() => {
                  const def = (runOutput as { definition: ExtensionDef }).definition;
                  setTab(def.kind);
                  hydrateEditor(null, def);
                  setNotice('AI 草稿已载入，尚未保存或启用。');
                }}
              >
                将 AI 草稿载入编辑器
              </Button>
            )}
            <div className="r-actions">
              <Button onClick={() => void watch(run.id)}>刷新状态</Button>
              {['queued', 'running', 'waiting', 'awaiting_approval', 'awaiting_input'].includes(run.status) && (
                <Button onClick={() => void cancelCurrentRun()}>取消运行</Button>
              )}
              {['interrupted', 'failed', 'paused'].includes(run.status) && run.error !== 'extension_budget_exhausted' && (
                <Button onClick={() => void resumeCurrentRun()} disabled={busy}>从安全检查点恢复</Button>
              )}
            </div>
          </section>
        )}
      </section>
    </div>
  );
}
