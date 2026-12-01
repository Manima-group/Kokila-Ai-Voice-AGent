"use client";

// Small dependency-free charts (SVG/CSS). Every chart has a text alternative for screen readers.

export function Columns({ data, label, height = 160 }: { data: { key: string; value: number; secondary?: number; hint?: string }[]; label: string; height?: number }) {
  const max = Math.max(1, ...data.map((d) => d.value));
  if (!data.length || data.every((d) => d.value === 0)) return <EmptyChart />;
  return (
    <figure aria-label={label}>
      <div className="flex items-end gap-[3px]" style={{ height }} role="img" aria-label={`${label}: ${data.map((d) => `${d.key} ${d.value}`).join(", ")}`}>
        {data.map((d) => (
          <div key={d.key} className="group relative flex h-full flex-1 flex-col justify-end" title={`${d.hint ?? d.key}: ${d.value}${d.secondary != null ? ` (${d.secondary} connected)` : ""}`}>
            <div className="flex w-full flex-col justify-end overflow-hidden rounded-t bg-brand-200" style={{ height: `${(d.value / max) * 100}%` }}>
              {d.secondary != null && <div className="w-full bg-brand-500" style={{ height: `${d.value ? (d.secondary / d.value) * 100 : 0}%` }} />}
            </div>
          </div>
        ))}
      </div>
      <div className="mt-1 flex justify-between text-[10px] text-muted"><span>{data[0].key}</span><span>{data[data.length - 1].key}</span></div>
    </figure>
  );
}

export function HBars({ data, label }: { data: { key: string; value: number; note?: string }[]; label: string }) {
  const max = Math.max(1, ...data.map((d) => d.value));
  if (!data.length || data.every((d) => d.value === 0)) return <EmptyChart />;
  return (
    <ul className="space-y-2" aria-label={label}>
      {data.map((d) => (
        <li key={d.key} className="text-sm">
          <div className="flex justify-between"><span className="capitalize">{d.key.replaceAll("_", " ")}</span><span className="font-medium">{d.value}{d.note ? <span className="ml-1 text-xs font-normal text-muted">{d.note}</span> : null}</span></div>
          <div className="mt-1 h-2 rounded-full bg-panel"><div className="h-full rounded-full bg-brand-500" style={{ width: `${(d.value / max) * 100}%` }} /></div>
        </li>
      ))}
    </ul>
  );
}

export function Funnel({ stages }: { stages: { stage: string; count: number }[] }) {
  const top = Math.max(1, stages[0]?.count ?? 0);
  if (!stages.length || !stages[0].count) return <EmptyChart />;
  return (
    <ol className="space-y-2.5" aria-label="Conversion funnel">
      {stages.map((s, i) => (
        <li key={s.stage} className="text-sm">
          <div className="flex justify-between">
            <span>{s.stage}</span>
            <span className="font-medium">{s.count}{i > 0 && stages[i - 1].count ? <span className="ml-1 text-xs font-normal text-muted">{Math.round((s.count / stages[i - 1].count) * 100)}% of previous</span> : null}</span>
          </div>
          <div className="mt-1 h-3 rounded bg-panel"><div className="h-full rounded bg-brand-500" style={{ width: `${(s.count / top) * 100}%`, opacity: 1 - i * 0.13 }} /></div>
        </li>
      ))}
    </ol>
  );
}

export function EmptyChart() {
  return <div className="flex h-32 items-center justify-center rounded-lg bg-panel text-sm text-muted">No calls in this range yet</div>;
}
