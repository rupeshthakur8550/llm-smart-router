import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis
} from "recharts";
import { FiArrowDownRight, FiArrowUpRight } from "react-icons/fi";
import type { CallerRecord, OverviewResponse, TraceItem } from "../types";
import { Card, SpotlightCard } from "./ui";
import { TooltipBox } from "./OverviewVariants";

const TIER_COLORS: Record<string, string> = {
  economy: "#0ea5e9",
  balanced: "#8b5cf6",
  code: "#10b981",
  reasoning: "#f59e0b"
};

function DeltaPill({
  label,
  tone = "positive"
}: {
  label: string;
  tone?: "positive" | "negative" | "neutral";
}) {
  const cls =
    tone === "positive"
      ? "bg-emerald-500/12 text-emerald-700 dark:text-emerald-300"
      : tone === "negative"
        ? "bg-rose-500/12 text-rose-700 dark:text-rose-300"
        : "bg-[var(--bg-muted)] text-[var(--text-secondary)]";
  return (
    <span className={`rounded-md px-2 py-0.5 font-mono text-[11px] font-medium ${cls}`}>
      {label}
    </span>
  );
}

function SemiArcGauge({
  value,
  label,
  footerLabel,
  footerValue
}: {
  value: number | string;
  label: string;
  footerLabel: string;
  footerValue: string | number;
}) {
  const r = 64;
  const halfCircumference = Math.PI * r;
  const progress = 0.72;
  const dashOffset = halfCircumference * (1 - progress);

  return (
    <Card className="flex flex-col justify-between p-5">
      <div className="text-sm font-semibold text-[var(--text-primary)]">Active Callers</div>

      <div className="relative mx-auto my-2 flex flex-col items-center justify-center">
        <svg viewBox="0 0 160 95" className="h-28 w-44">
          <path
            d="M 16 84 A 64 64 0 0 1 144 84"
            fill="none"
            stroke="var(--bg-muted)"
            strokeWidth="10"
            strokeLinecap="round"
          />
          <path
            d="M 16 84 A 64 64 0 0 1 144 84"
            fill="none"
            stroke="#34d399"
            strokeWidth="10"
            strokeLinecap="round"
            strokeDasharray={halfCircumference}
            strokeDashoffset={dashOffset}
          />
        </svg>
        <div className="-mt-11 text-center">
          <div className="text-2xl font-semibold tabular-nums tracking-tight text-[var(--text-primary)]">
            {value}
          </div>
          <div className="text-[11px] text-[var(--text-muted)]">{label}</div>
        </div>
      </div>

      <div className="flex items-center justify-between border-t border-[var(--border-subtle)] pt-3 text-xs">
        <span className="text-[var(--text-muted)]">{footerLabel}</span>
        <span className="font-mono font-semibold text-[var(--text-primary)]">{footerValue}</span>
      </div>
    </Card>
  );
}

function RoutingFunnelCard({
  total,
  verified,
  settled,
  errors
}: {
  total: number;
  verified: number;
  settled: number;
  errors: number;
}) {
  const safeTotal = Math.max(1, total);
  const stages = [
    { label: "Incoming", count: total, pct: 100 },
    { label: "Classified", count: total, pct: 100 },
    { label: "Dispatched", count: Math.max(0, total - errors), pct: Math.round(((total - errors) / safeTotal) * 100) },
    { label: "Settled", count: settled || verified, pct: Math.round(((settled || verified) / safeTotal) * 100) }
  ];

  // 24 vertical pill bars (6 per stage) matching the Skymetrics conversion funnel
  const bars: Array<{ height: number; active: boolean }> = [];
  stages.forEach((st) => {
    const baseH = Math.max(18, st.pct);
    for (let i = 0; i < 6; i++) {
      bars.push({
        height: i === 0 ? baseH : Math.max(14, baseH - i * 4),
        active: i === 0
      });
    }
  });

  return (
    <Card className="flex flex-col justify-between p-5">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">Routing pipeline</h3>
          <p className="mt-0.5 text-xs text-[var(--text-muted)]">
            Request flow from intake to ledger settlement
          </p>
        </div>
        <div className="text-right">
          <div className="text-[11px] text-[var(--text-muted)]">Completion rate</div>
          <div className="mt-0.5 flex items-center justify-end gap-1.5">
            <span className="text-xl font-semibold tabular-nums text-[var(--text-primary)]">
              {stages[2].pct}%
            </span>
            <DeltaPill label={`${total} req`} tone="positive" />
          </div>
        </div>
      </div>

      <div className="mt-5">
        <div className="grid grid-cols-4 gap-2 text-xs font-semibold tabular-nums text-[var(--text-primary)]">
          {stages.map((s) => (
            <div key={s.label}>{s.pct}%</div>
          ))}
        </div>
        <div className="my-2.5 flex h-28 items-end gap-1.5">
          {bars.map((b, i) => (
            <div
              key={i}
              style={{ height: `${b.height}%` }}
              className={`flex-1 rounded-full transition-all duration-300 ${
                b.active ? "bg-emerald-400" : "bg-[var(--bg-muted)]"
              }`}
            />
          ))}
        </div>
        <div className="grid grid-cols-4 gap-2 pt-1 text-xs">
          {stages.map((s) => (
            <div key={s.label}>
              <div className="text-[11px] text-[var(--text-muted)]">{s.label}</div>
              <div className="font-mono font-semibold text-[var(--text-primary)]">{s.count}</div>
            </div>
          ))}
        </div>
      </div>
    </Card>
  );
}

export function OverviewView({
  data,
  callers = [],
  connectionsCount = 0,
  verifiedModelsCount = 0,
  totalModelsCount = 0,
  auditEventsCount = 0
}: {
  data: OverviewResponse;
  traces?: TraceItem[];
  callers?: CallerRecord[];
  connectionsCount?: number;
  verifiedModelsCount?: number;
  totalModelsCount?: number;
  auditEventsCount?: number;
}) {
  const { kpis } = data;

  const kpiCards = [
    {
      title: "Total Requests",
      pill: `${kpis.success_rate_pct}% ok`,
      tone: "positive" as const,
      value: kpis.total_requests.toLocaleString(),
      up: true,
      sub: `Across ${kpis.active_callers} active callers`
    },
    {
      title: "Errors",
      pill: `${kpis.error_count} failed`,
      tone: kpis.error_count > 0 ? ("negative" as const) : ("positive" as const),
      value: kpis.error_count.toLocaleString(),
      up: kpis.error_count === 0,
      sub: `Cache hit ${kpis.cache_hit_rate_pct}%`
    },
    {
      title: "Settled Spend",
      pill: `$${kpis.reserved_cost_usd.toFixed(3)} hold`,
      tone: "neutral" as const,
      value: `$${kpis.actual_cost_usd.toFixed(4)}`,
      up: true,
      sub: "Atomic reservation ledger"
    },
    {
      title: "Total Tokens",
      pill: `${data.window_hours}h`,
      tone: "neutral" as const,
      value: kpis.total_tokens.toLocaleString(),
      up: true,
      sub: `Blended $${
        kpis.total_tokens > 0
          ? ((kpis.actual_cost_usd / kpis.total_tokens) * 1000).toFixed(4)
          : "0.0000"
      }/1K`
    },
    {
      title: "Median Latency",
      pill: `p95 ${kpis.latency_p95_ms}ms`,
      tone: "positive" as const,
      value: `${kpis.latency_p50_ms} ms`,
      up: true,
      sub: `p99 tail ${kpis.latency_p99_ms} ms`
    }
  ];

  const totalTierCount =
    data.tier_breakdown.reduce((acc, t) => acc + t.count, 0) || 1;

  return (
    <div className="space-y-5">
      {/* Row 1: 5-Card Skymetrics KPI Strip */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
        {kpiCards.map((k) => (
          <SpotlightCard key={k.title} className="group p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-[var(--text-muted)]">{k.title}</span>
              <DeltaPill label={k.pill} tone={k.tone} />
            </div>
            <div className="mt-2.5 flex items-center gap-2">
              <span className="text-2xl font-semibold tabular-nums tracking-tight text-[var(--text-primary)]">
                {k.value}
              </span>
              <span
                className={`inline-flex h-5 w-5 items-center justify-center rounded-full transition-transform duration-200 group-hover:scale-110 ${
                  k.up
                    ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-300"
                    : "bg-rose-500/15 text-rose-600 dark:text-rose-300"
                }`}
              >
                {k.up ? (
                  <FiArrowUpRight className="h-3 w-3" />
                ) : (
                  <FiArrowDownRight className="h-3 w-3" />
                )}
              </span>
            </div>
            <div className="mt-1.5 text-[11px] text-[var(--text-muted)]">{k.sub}</div>
          </SpotlightCard>
        ))}
      </div>

      {/* Row 2: Hero Throughput Chart + Vertical Pill Routing Funnel */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        <Card className="p-5 lg:col-span-7">
          <div className="mb-4 flex flex-wrap items-start justify-between gap-4">
            <div>
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                Requests & Errors
              </h3>
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                Completions {kpis.success_rate_pct}% healthy across {data.window_hours}h window
              </p>
            </div>
            <div className="flex items-center gap-6">
              <div>
                <div className="flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
                  <span className="h-2 w-2 rounded-full bg-emerald-500" />
                  Total requests
                </div>
                <div className="mt-0.5 flex items-center gap-1.5">
                  <span className="text-xl font-semibold tabular-nums text-[var(--text-primary)]">
                    {kpis.total_requests.toLocaleString()}
                  </span>
                  <DeltaPill label={`${kpis.success_rate_pct}%`} tone="positive" />
                </div>
              </div>
              <div>
                <div className="flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
                  <span className="h-2 w-2 rounded-full bg-slate-400" />
                  Errors
                </div>
                <div className="mt-0.5 flex items-center gap-1.5">
                  <span className="text-xl font-semibold tabular-nums text-[var(--text-primary)]">
                    {kpis.error_count}
                  </span>
                  <DeltaPill
                    label={kpis.error_count === 0 ? "0%" : `${kpis.error_count}`}
                    tone={kpis.error_count > 0 ? "negative" : "neutral"}
                  />
                </div>
              </div>
            </div>
          </div>

          <div className="h-60">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={data.timeseries}>
                <defs>
                  <linearGradient id="skyReq" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#10b981" stopOpacity={0.22} />
                    <stop offset="95%" stopColor="#10b981" stopOpacity={0.0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" vertical={false} />
                <XAxis
                  dataKey="bucket"
                  tick={{ fill: "var(--chart-axis)", fontSize: 11 }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis
                  tick={{ fill: "var(--chart-axis)", fontSize: 11 }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip content={<TooltipBox />} />
                <Area
                  type="monotone"
                  name="Requests"
                  dataKey="requests"
                  stroke="#10b981"
                  strokeWidth={2.2}
                  fill="url(#skyReq)"
                />
                <Area
                  type="monotone"
                  name="Errors"
                  dataKey="errors"
                  stroke="#94a3b8"
                  strokeWidth={1.8}
                  fillOpacity={0.08}
                  fill="#94a3b8"
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </Card>

        <div className="lg:col-span-5">
          <RoutingFunnelCard
            total={kpis.total_requests}
            verified={verifiedModelsCount}
            settled={data.reservation_states.SETTLED ?? kpis.success_count}
            errors={kpis.error_count}
          />
        </div>
      </div>

      {/* Row 3: Semi-Arc Gauge + Segmented Mix & Infra + Clean Top Callers Table */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        <div className="lg:col-span-3">
          <SemiArcGauge
            value={kpis.active_callers}
            label="Unique Callers"
            footerLabel="Total Reservations"
            footerValue={Object.values(data.reservation_states).reduce((a, b) => a + b, 0)}
          />
        </div>

        <Card className="flex flex-col justify-between p-5 lg:col-span-5">
          <div>
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">
              Routing Tiers & Catalog
            </h3>
            <div className="mt-3 grid grid-cols-4 gap-3 text-xs">
              <div>
                <div className="text-[11px] text-[var(--text-muted)]">Connections</div>
                <div className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
                  {connectionsCount}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-[var(--text-muted)]">Verified</div>
                <div className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
                  {verifiedModelsCount}/{totalModelsCount}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-[var(--text-muted)]">Audit Logs</div>
                <div className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
                  {auditEventsCount.toLocaleString()}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-[var(--text-muted)]">Langfuse</div>
                <div className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
                  {data.langfuse.configured ? "On" : "Local"}
                </div>
              </div>
            </div>
          </div>

          <div className="my-4 flex h-2.5 w-full overflow-hidden rounded-full bg-[var(--bg-muted)]">
            {data.tier_breakdown.map((t) => (
              <div
                key={t.tier}
                style={{
                  width: `${(t.count / totalTierCount) * 100}%`,
                  backgroundColor: TIER_COLORS[t.tier] ?? "#64748b"
                }}
                className="h-full"
              />
            ))}
          </div>

          <div className="grid grid-cols-2 gap-x-6 gap-y-2 text-xs">
            {data.tier_breakdown.map((t) => (
              <div key={t.tier} className="flex items-center justify-between">
                <span className="flex items-center gap-2 capitalize text-[var(--text-secondary)]">
                  <span
                    className="h-2 w-2 rounded-full"
                    style={{ backgroundColor: TIER_COLORS[t.tier] ?? "#64748b" }}
                  />
                  {t.tier}
                </span>
                <span className="font-mono font-semibold text-[var(--text-primary)]">
                  {t.count}
                </span>
              </div>
            ))}
            {data.top_models.slice(0, 2).map((m) => (
              <div key={m.model} className="flex items-center justify-between">
                <span className="flex items-center gap-2 truncate text-[var(--text-secondary)]">
                  <span className="h-2 w-2 rounded-full bg-indigo-400" />
                  <span className="truncate font-mono">{m.model}</span>
                </span>
                <span className="font-mono font-semibold text-[var(--text-primary)]">
                  {m.requests}
                </span>
              </div>
            ))}
          </div>
        </Card>

        <Card className="flex flex-col justify-between p-5 lg:col-span-4">
          <h3 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">
            Usage by Caller
          </h3>
          <div className="space-y-2.5 text-xs">
            <div className="grid grid-cols-3 text-[11px] font-medium text-[var(--text-muted)]">
              <span>Caller</span>
              <span className="text-center">Requests</span>
              <span className="text-right">Spend</span>
            </div>
            {callers.slice(0, 4).map((c) => (
              <div
                key={`${c.virtual_key_id}-${c.user_id}`}
                className="grid grid-cols-3 items-center py-1"
              >
                <span className="truncate font-medium text-[var(--text-primary)]">
                  {c.user_id}
                </span>
                <span className="flex items-center justify-center gap-1 font-mono text-[var(--text-secondary)]">
                  {c.requests}
                  <span className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-emerald-500/15 text-emerald-500">
                    <FiArrowUpRight className="h-2.5 w-2.5" />
                  </span>
                </span>
                <span className="text-right font-mono font-semibold text-[var(--text-primary)]">
                  ${c.cost_used_usd.toFixed(4)}
                </span>
              </div>
            ))}
            {callers.length === 0 && (
              <div className="py-6 text-center text-[var(--text-muted)]">No callers yet.</div>
            )}
          </div>
        </Card>
      </div>
    </div>
  );
}
