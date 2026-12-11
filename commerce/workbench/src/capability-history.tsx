import { useEffect, useRef, useState } from 'react';
import { api, errorText } from './api';
import { Badge, Button, Empty, ErrorNotice, Panel } from './ui';
import { historyRows, timeText, type MemoryRecord } from './capability-history-state';
import { ImprovementCandidates } from './improvement-candidates';
import './adoption.css';

interface Loaded { items: MemoryRecord[] | null; truncated: boolean; errors: string[] }

/** Read-only. It lists what the existing stores already recorded and performs no write, model call or retry. */
export function CapabilityHistory({ demo }: { demo: boolean }) {
  const [data, setData] = useState<Loaded | null>(null), [loading, setLoading] = useState(true);
  const generation = useRef(0);
  async function load() {
    const request = ++generation.current; setLoading(true);
    const [memory] = await Promise.allSettled([
      api<{ items: MemoryRecord[]; truncated: boolean }>('commerce_memory_list', { synthetic: demo }),
    ]);
    if (request !== generation.current) return;
    const errors: string[] = [];
    if (memory.status === 'rejected') errors.push(`事实与摘要未读到：${errorText(memory.reason)}`);
    setData({
      items: memory.status === 'fulfilled' ? memory.value.items : null,
      truncated: memory.status === 'fulfilled' && memory.value.truncated,
      errors,
    });
    setLoading(false);
  }
  useEffect(() => { setData(null); void load(); return () => { generation.current++; }; }, [demo]);
  const rows = data ? historyRows(data.items || []) : [];
  return <div>
    <p className="adoption-notice">{demo ? '合成验证范围' : '本机资料范围'} · 只读。这里按建立时间列出已有的事实与摘要记录；确认或撤回发生的时间没有单独记录，以修订号为准。改进候选来自真实运行中重复出现的失败，见下方；基线与候选评估、版本回滚目前没有记录来源，此处不展示。</p>
    {data?.errors.map(text => <ErrorNotice key={text}>{text}</ErrorNotice>)}
    <ImprovementCandidates />
    <Panel title="进化记录" action={<Button disabled={loading} onClick={() => void load()}>刷新</Button>}>
      {rows.length ? <ul className="adoption-list">{rows.map(row => <li className="adoption-item" key={row.key}>
        <div className="adoption-actions"><Badge>{row.label}</Badge><Badge tone={row.tone}>{row.status}</Badge></div>
        <p>{row.title}</p><p className="adoption-scope">{timeText(row.at)} · {row.meta.join(' · ')}</p>
      </li>)}</ul> : <Empty>{loading ? '正在读取记录…' : data?.errors.length ? '记录未读全，见上方提示。' : '当前范围尚无事实或摘要记录。'}</Empty>}
      {data?.truncated && <p className="adoption-scope">事实与摘要超过 500 条，仅显示最近 500 条。</p>}
    </Panel>
  </div>;
}
