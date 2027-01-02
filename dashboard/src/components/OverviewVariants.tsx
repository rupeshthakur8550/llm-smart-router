import { Card, cn } from "./ui";

export function TooltipBox({
  active,
  payload,
  label
}: {
  active?: boolean;
  payload?: Array<{ name?: string; value?: number | string; color?: string }>;
  label?: string;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3.5 py-2.5 text-xs shadow-lg">
      {label && <div className="mb-1.5 font-medium text-[var(--text-secondary)]">{label}</div>}
      <div className="space-y-1">
        {payload.map((entry, idx) => (
          <div key={idx} className="flex items-center justify-between gap-4">
            <span className="flex items-center gap-1.5 text-[var(--text-muted)]">
              <span
                className="h-2 w-2 rounded-full"
                style={{ backgroundColor: entry.color ?? "#0ea5e9" }}
              />
              {entry.name}
            </span>
            <span className="font-mono font-semibold text-[var(--text-primary)]">
              {entry.value}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

export function MiniSparkline({
  values,
  color = "#0ea5e9"
}: {
  values: number[];
  color?: string;
}) {
  const pts = values.length >= 2 ? values : [0, ...values, 1];
  const min = Math.min(...pts);
  const max = Math.max(...pts);
  const span = max - min || 1;
  const w = 88;
  const h = 26;
  const coords = pts
    .map((v, i) => {
      const x = (i / (pts.length - 1)) * w;
      const y = h - ((v - min) / span) * (h - 4) - 2;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");

  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} className="overflow-visible">
      <polyline
        fill="none"
        stroke={color}
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        points={coords}
      />
    </svg>
  );
}

export function RadialRing({
  label,
  valueText,
  pct,
  color
}: {
  label: string;
  valueText: string;
  pct: number;
  color: string;
}) {
  const clamped = Math.max(0, Math.min(100, pct));
  const r = 30;
  const c = 2 * Math.PI * r;
  const offset = c - (clamped / 100) * c;

  return (
    <Card className="flex items-center gap-4 p-4">
      <div className="relative flex h-20 w-20 shrink-0 items-center justify-center">
        <svg className="h-20 w-20 -rotate-90" viewBox="0 0 72 72">
          <circle
            cx="36"
            cy="36"
            r={r}
            fill="none"
            stroke="var(--bg-muted)"
            strokeWidth="6"
          />
          <circle
            cx="36"
            cy="36"
            r={r}
            fill="none"
            stroke={color}
            strokeWidth="6"
            strokeLinecap="round"
            strokeDasharray={c}
            strokeDashoffset={offset}
          />
        </svg>
        <span className="absolute font-mono text-xs font-semibold text-[var(--text-primary)]">
          {Math.round(clamped)}%
        </span>
      </div>
      <div>
        <div className="text-xs font-medium text-[var(--text-muted)]">{label}</div>
        <div className="mt-1 text-lg font-semibold text-[var(--text-primary)]">{valueText}</div>
      </div>
    </Card>
  );
}

export function SegmentedBar({
  items,
  colors
}: {
  items: Array<{ label: string; value: number }>;
  colors: Record<string, string>;
}) {
  const total = items.reduce((acc, x) => acc + x.value, 0) || 1;
  return (
    <div className="space-y-3">
      <div className="flex h-3.5 w-full overflow-hidden rounded-full bg-[var(--bg-muted)]">
        {items.map((item) => {
          const width = (item.value / total) * 100;
          if (width <= 0) return null;
          return (
            <div
              key={item.label}
              title={`${item.label}: ${item.value}`}
              style={{
                width: `${width}%`,
                backgroundColor: colors[item.label] ?? "#64748b"
              }}
              className="h-full transition-all duration-300"
            />
          );
        })}
      </div>
      <div className="flex flex-wrap gap-3 text-xs">
        {items.map((item) => (
          <div key={item.label} className="flex items-center gap-1.5 text-[var(--text-secondary)]">
            <span
              className={cn("h-2.5 w-2.5 rounded-full")}
              style={{ backgroundColor: colors[item.label] ?? "#64748b" }}
            />
            <span className="capitalize">{item.label}</span>
            <span className="font-mono text-[var(--text-muted)]">
              ({Math.round((item.value / total) * 100)}%)
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
