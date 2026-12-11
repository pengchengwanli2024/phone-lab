/** Pure projections for the read-only requirement acceptance index. */
export interface AcceptanceGroup {
  id: string;
  label: string;
}

export interface AcceptanceLink {
  label: string;
  path: string;
  exists: boolean;
  changed_since_receipt?: boolean;
}

export interface AcceptanceRequirement {
  id: string;
  title: string;
  priority: string;
  phase: string;
  group: AcceptanceGroup;
  entry: string;
  acceptance: string;
  local_evidence: string;
  external_boundary: string;
  evidence_links: AcceptanceLink[];
  local_evidence_present: boolean;
  external_signoff: ExternalSignoffState;
  current_external_record: AcceptanceEvidenceRecord | null;
  external_records: AcceptanceEvidenceRecord[];
  ozon_scope?: {
    scope: Pick<AcceptanceEvidenceRecord['scope'], 'platform' | 'store_ref' | 'market' | 'object_ref'>;
    ready: boolean;
  } | null;
}

export interface AcceptanceEvidenceRecord {
  id: string;
  requirement_id: string;
  lane: string;
  status: 'accepted' | 'rejected' | 'partial';
  reviewer: string;
  observed_at: string;
  valid_until: string | null;
  scope: {
    platform: string;
    store_ref: string;
    market: string;
    object_ref: string;
    environment: string;
  };
  source_ref: string;
  source_sha256: string;
  limitations: string[];
  note: string;
  document_sha256: string;
  created_at: string;
  record_sha256: string;
}

export type ExternalSignoffState =
  | 'not_recorded'
  | 'recorded_accepted'
  | 'recorded_rejected'
  | 'recorded_partial'
  | 'expired'
  | 'stale_requirement_version'
  | 'stale_live_scope';

export interface AcceptanceIndex {
  schema: 'commerce-acceptance-index-v1';
  read_only: true;
  actions_enabled: false;
  external_execution_allowed: false;
  checked_at: number;
  source: {
    document: string;
    document_sha256: string;
    requirements_total: number;
    groups: AcceptanceGroup[];
    group_counts: Record<string, number>;
    local_evidence_linked: number;
    broken_evidence_links: number;
  };
  summary: {
    requirements_total: number;
    local_evidence_linked: number;
    external_signoff_recorded: number;
    external_signoff_pending: number;
    external_requirements_with_records: number;
    external_records_total: number;
  };
  engineering: {
    status: string;
    available: boolean;
    synthetic: boolean;
    run_id?: string | null;
    profile?: string | null;
    required_gates?: number;
    passed_gates?: number;
    python_tests?: number | null;
    python_modules?: number | null;
    frontend_tests?: number | null;
    source_drift?: number;
    source_binding?: {status:string;changed_files?:number};
    not_run?: number;
    network_denials?: number;
    scratch_cleaned?: boolean;
    finished_at?: string | null;
    sha256?: string;
  };
  stability: {
    status: string;
    formal_acceptance: boolean;
    elapsed_seconds?: number | null;
    samples?: number | null;
    max_gap_seconds?: number | null;
    observation_errors?: number | null;
  };
  external_lanes: {
    id: string;
    label: string;
    detail: string;
    status: 'needs_external_evidence' | 'evidence_recorded';
    accepted_requirements: number;
  }[];
  requirements: AcceptanceRequirement[];
}

export interface AcceptanceHandoff {
  schema: 'commerce-external-acceptance-handoff-v1';
  handoff_status: 'awaiting_external_evidence';
  export_is_evidence: false;
  external_execution_allowed: false;
  requirements: {
    id: string;
    title: string;
    required_external_evidence: string;
    return_record: {
      lane: string;
      result: string | null;
      reviewer: string;
      observed_at: string;
      valid_until: string;
      source_ref: string;
      source_sha256: string;
      notes: string;
      limitations: string[];
      confirmed: false;
    };
  }[];
  package_sha256: string;
}

export interface AcceptanceHandoffPreview {
  schema: 'commerce-acceptance-handoff-preview-v1';
  read_only: true;
  external_execution_allowed: false;
  current_requirement_version: boolean;
  requirements_document_sha256: string;
  input_sha256: string;
  summary: {
    requirements_total: number;
    blank_records: number;
    ready_records: number;
    invalid_records: number;
    issue_count: number;
  };
  can_import: boolean;
  blocked_reason: string | null;
  issues: {requirement_id: string | null; code: string}[];
  records: {
    requirement_id: string;
    state: 'blank' | 'ready' | 'invalid';
    error: string | null;
    status?: string;
    lane?: string;
    reviewer?: string;
    observed_at?: string;
  }[];
  preview_sha256: string;
}

export interface AcceptanceHandoffImport {
  schema: 'commerce-acceptance-handoff-import-v1';
  external_execution_allowed: false;
  independently_verified: false;
  preview_sha256: string;
  input_sha256: string;
  imported_count: number;
  imported_record_ids: string[];
  requirements: string[];
  replayed: boolean;
}

export const externalStatus = {
  not_recorded: '待外部签收',
  recorded_accepted: '已登记·未独立核实',
  recorded_rejected: '外部结果为拒绝',
  recorded_partial: '外部结果为部分通过',
  expired: '外部证据已过期',
  stale_requirement_version: '需求版本已变化',
  stale_live_scope: '待核对当前 Ozon 快照',
} as const;
export const externalStatusTone: Record<ExternalSignoffState, string> = {
  not_recorded: 'warning',
  recorded_accepted: 'green',
  recorded_rejected: 'danger',
  recorded_partial: 'warning',
  expired: 'warning',
  stale_requirement_version: 'warning',
  stale_live_scope: 'warning',
};
export const laneStatus = {
  needs_external_evidence: '待外部证据',
  evidence_recorded: '已登记证据',
} as const;

export function engineeringStatus(value: AcceptanceIndex['engineering']): {label: string; tone: string} {
  if (value.status === 'invalid') return {label: '回执无效', tone: 'danger'};
  if (!value.available || value.status === 'not_recorded') return {label: '未读到回执', tone: 'gray'};
  if (value.status === 'stale') return {label: '旧版本门禁通过', tone: 'warning'};
  if (value.status === 'in_progress') return {label: '验证进行中', tone: 'blue'};
  if (value.status === 'interrupted') return {label: '验证已中断', tone: 'warning'};
  if (value.source_binding?.status === 'matched' && value.required_gates
      && value.passed_gates === value.required_gates && !value.source_drift && !value.not_run && !value.network_denials
      && value.scratch_cleaned) {
    if(value.synthetic && value.status==='fixture_passed') return {label:'合成门禁通过',tone:'blue'};
    if(value.status==='passed'&&!value.synthetic) return value.profile==='fast'
      ? {label:'当前源码快速门禁通过',tone:'blue'} : {label:'当前源码工程门禁通过',tone:'green'};
  }
  if (value.status === 'failed') return {label: '工程门禁未通过', tone: 'danger'};
  return {label: '工程回执待核对', tone: 'warning'};
}

export function stabilityStatus(value: AcceptanceIndex['stability']): {label: string; tone: string} {
  if (value.formal_acceptance && value.status === 'passed') return {label: '完整窗口通过', tone: 'green'};
  if (value.status === 'in_progress') return {label: '观察窗口进行中', tone: 'warning'};
  if (value.status === 'unknown' || !value.status) return {label: '未读到稳定性回执', tone: 'gray'};
  return {label: '稳定性待核对', tone: 'warning'};
}

export function visibleRequirements(
  requirements: AcceptanceRequirement[],
  search: string,
  group: string,
): AcceptanceRequirement[] {
  const needle = search.trim().toLocaleLowerCase('zh-CN');
  return requirements.filter(row => {
    if (group !== 'all' && row.group.id !== group) return false;
    if (!needle) return true;
    return [
      row.id,
      row.title,
      row.priority,
      row.phase,
      row.group.label,
      row.acceptance,
      row.local_evidence,
      row.external_boundary,
    ].join(' ').toLocaleLowerCase('zh-CN').includes(needle);
  });
}

export function requirementSummary(value: AcceptanceIndex): string {
  const total = value.summary.requirements_total;
  const local = value.summary.local_evidence_linked;
  const pending = value.summary.external_signoff_pending;
  return `${local}/${total} 项可定位本地依据 · ${pending} 项仍待外部签收`;
}
