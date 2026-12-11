/** Read-only projection of existing memory records. Nothing here is inferred. */
export interface MemoryRecord {
  id: string; layer: string; content: string; title?: string; status: string; effective_status: string;
  revision: number; synthetic: boolean; created_at?: number; invalid_reason?: string | null;
  supersedes?: { id: string; revision: number };
}
export interface HistoryRow {
  key: string; kind: 'memory'; at: number | null; label: string; title: string;
  status: string; tone: 'gray' | 'warning'; meta: string[];
}

const memoryStatus: Record<string, string> = {
  proposed: '待确认', confirmed: '已人工确认', active: '有效摘要', stale: '来源或事实已失效', withdrawn: '已撤回',
};
const warning = new Set(['stale', 'withdrawn']);
/** Unknown codes stay visible instead of being mapped to a neighbouring state. */
const named = (table: Record<string, string>, code: string) => table[code] || `原记录：${code}`;
const short = (value: string, size: number) => value.length > size ? value.slice(0, size) + '…' : value;

export function memoryRows(items: MemoryRecord[]): HistoryRow[] {
  return items.map(item => {
    const state = item.effective_status || item.status;
    const meta = [`修订 ${item.revision}`];
    if (item.supersedes) meta.push(`纠正旧事实 ${short(item.supersedes.id, 15)}（修订 ${item.supersedes.revision}）`);
    if (item.invalid_reason) meta.push(`失效原因：${item.invalid_reason}`);
    return {
      key: 'memory:' + item.id, kind: 'memory' as const,
      at: typeof item.created_at === 'number' && Number.isFinite(item.created_at) ? item.created_at * 1000 : null,
      label: item.layer === 'L3' ? '摘要' : '事实', title: short(item.title || item.content, 120),
      status: named(memoryStatus, state), tone: warning.has(state) ? 'warning' as const : 'gray' as const, meta,
    };
  });
}

/** Newest first; records without a readable time sink to the end rather than getting a guessed one. */
export function historyRows(items: MemoryRecord[]): HistoryRow[] {
  return [...memoryRows(items)]
    .sort((a, b) => a.at === null ? (b.at === null ? 0 : 1) : b.at === null ? -1 : b.at - a.at);
}

export function timeText(at: number | null): string {
  if (at === null) return '时间未记录';
  const d = new Date(at), two = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}`;
}
