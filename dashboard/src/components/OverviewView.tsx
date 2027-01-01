import {
  Area,
  AreaChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis
} from "recharts";
import {
  FiActivity,
  FiCheckCircle,
  FiCpu,
  FiDollarSign,
  FiUsers,
  FiZap
} from "react-icons/fi";
import type { CallerRecord, OverviewResponse, TraceItem } from "../types";
import { Badge, Card, SpotlightCard } from "./ui";
import { MiniSparkline, SegmentedBar, TooltipBox } from "./OverviewVariants";

const TIER_COLORS: Record<string, string> = {
  economy: "#0ea5e9",
  balanced: "#8b5cf6",
  code: "#10b981",
  reasoning: "#f59e0b"
};

export function OverviewView({
  data,
  traces = [],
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
  const reqSpark = data.timeseries.map((t) => t.requests);
  const costSpark = data.timeseries.map((t) => t.cost_usd);

  const kpiCards = [
    {
      title: "Total Requests",
      value: kpis.total_requests.toLocaleString(),
      sub: `${kpis.success_count} ok · ${kpis.error_count} errors`,
      icon: <FiActivity className="h-4 w-4 text-sky-500" />,
      spark: reqSpark,
      color: "#0ea5e9"
    },
    {
      title: "Success Rate",
      value: `${kpis.success_rate_pct}%`,
      sub: `Cache hit ${kpis.cache_hit_rate_pct}%`,
      icon: <FiCheckCircle className="h-4 w-4 text-emerald-500" />,
      spark: [95, 98, 99, kpis.success_rate_pct],
      color: "#10b981"
    },
    {
      title: "Settled Spend",
      value: `$${kpis.actual_cost_usd.toFixed(4)}`,
      sub: `$${kpis.reserved_cost_usd.toFixed(4)} reserved`,
      icon: <FiDollarSign className="h-4 w-4 text-amber-500" />,
      spark: costSpark,
      color: "#f59e0b"
    },
    {
      title: "Total Tokens",
      value: kpis.total_tokens.toLocaleString(),
      sub: `Window: ${data.window_hours}h`,
      icon: <FiCpu className="h-4 w-4 text-violet-500" />,
      spark: reqSpark.map((r) => r * 80),
      color: "#8b5cf6"
    },
    {
      title: "Latency p50 / p95",
      value: `${kpis.latency_p50_ms} ms`,
      sub: `p95 ${kpis.latency_p95_ms} ms · p99 ${kpis.latency_p99_ms} ms`,
      icon: <FiZap className="h-4 w-4 text-cyan-500" />,
      spark: [kpis.latency_p50_ms, kpis.latency_p95_ms, kpis.latency_p99_ms],
      color: "#06b6d4"
    },
    {
      title: "Active Callers",
      value: kpis.active_callers.toLocaleString(),
      sub: data.langfuse.configured ? "Langfuse Connected" : "Local Telemetry",
      icon: <FiUsers className="h-4 w-4 text-indigo-500" />,
      spark: [1, Math.max(1, kpis.active_callers)],
      color: "#6366f1"
    }
  ];

  const tierItems = data.tier_breakdown.map((t) => ({ label: t.tier, value: t.count }));

  return (
    <div className="space-y-6">
      {/* Row 1: 6 Spotlight KPI Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        {kpiCards.map((k) => (
          <SpotlightCard key={k.title} className="p-4">
            <div className="flex items-center justify-between text-xs font-medium text-[var(--text-muted)]">
              <span>{k.title}</span>
              {k.icon}
            </div>
            <div className="mt-2 flex items-end justify-between gap-2">
              <div className="text-xl font-semibold tracking-tight text-[var(--text-primary)]">
                {k.value}
              </div>
              <MiniSparkline values={k.spark} color={k.color} />
            </div>
            <div className="mt-1.5 text-[11px] text-[var(--text-muted)]">{k.sub}</div>
          </SpotlightCard>
        ))}
      </div>

      {/* Row 2: Traffic & Routing Split */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <Card className="p-5 lg:col-span-2">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                Request Volume & Error Trend
              </h3>
              <p className="text-xs text-[var(--text-muted)]">
                Hourly gateway completions vs. errors
              </p>
            </div>
            <Badge variant="info">Live</Badge>
          </div>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={data.timeseries}>
                <defs>
                  <linearGradient id="v1Req" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#0ea5e9" stopOpacity={0.35} />
                    <stop offset="95%" stopColor="#0ea5e9" stopOpacity={0.0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis dataKey="bucket" tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                <YAxis tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                <Tooltip content={<TooltipBox />} />
                <Area
                  type="monotone"
                  name="Requests"
                  dataKey="requests"
                  stroke="#0ea5e9"
                  strokeWidth={2}
                  fill="url(#v1Req)"
                />
                <Area
                  type="monotone"
                  name="Errors"
                  dataKey="errors"
                  stroke="#f43f5e"
                  strokeWidth={2}
                  fillOpacity={0.15}
                  fill="#f43f5e"
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </Card>

        <Card className="flex flex-col justify-between p-5">
          <div>
            <h3 className="mb-1 text-sm font-semibold text-[var(--text-primary)]">
              Routing Tier Split
            </h3>
            <p className="text-xs text-[var(--text-muted)]">
              Query Analyzer tier distribution
            </p>
          </div>
          <div className="relative my-2 h-48">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie
                  data={data.tier_breakdown}
                  dataKey="count"
                  nameKey="tier"
                  innerRadius={52}
                  outerRadius={78}
                  paddingAngle={4}
                  strokeWidth={0}
                >
                  {data.tier_breakdown.map((entry) => (
                    <Cell
                      key={entry.tier}
                      fill={TIER_COLORS[entry.tier] ?? "#64748b"}
                    />
                  ))}
                </Pie>
                <Tooltip content={<TooltipBox />} />
              </PieChart>
            </ResponsiveContainer>
            <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
              <span className="text-xl font-bold text-[var(--text-primary)]">
                {kpis.total_requests}
              </span>
              <span className="text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                Routed
              </span>
            </div>
          </div>
          <SegmentedBar items={tierItems} colors={TIER_COLORS} />
        </Card>
      </div>

      {/* Row 3: Spend Curve + Top Models + Latency & Cache SLOs */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <Card className="p-5">
          <div className="mb-3 flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                Spend Burn (USD)
              </h3>
              <p className="text-xs text-[var(--text-muted)]">Hourly settled cost</p>
            </div>
            <span className="font-mono text-xs font-semibold text-emerald-500">
              ${kpis.actual_cost_usd.toFixed(4)}
            </span>
          </div>
          <div className="h-48">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={data.timeseries}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis dataKey="bucket" tick={{ fill: "var(--chart-axis)", fontSize: 10 }} />
                <YAxis tick={{ fill: "var(--chart-axis)", fontSize: 10 }} />
                <Tooltip content={<TooltipBox />} />
                <Line
                  type="monotone"
                  name="Cost ($)"
                  dataKey="cost_usd"
                  stroke="#10b981"
                  strokeWidth={2.5}
                  dot={{ r: 3, fill: "#10b981" }}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </Card>

        <Card className="flex flex-col justify-between p-5">
          <div>
            <div className="mb-3 flex items-center justify-between">
              <div>
                <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                  Top Models & Share
                </h3>
                <p className="text-xs text-[var(--text-muted)]">
                  Requests, tokens & cost per model
                </p>
              </div>
              <Badge variant="accent">{data.top_models.length} active</Badge>
            </div>
            <div className="space-y-3 text-xs">
              {data.top_models.length === 0 ? (
                <div className="py-8 text-center text-[var(--text-muted)]">
                  No model dispatches yet.
                </div>
              ) : (
                data.top_models.slice(0, 4).map((m) => {
                  const pct =
                    kpis.total_requests > 0
                      ? Math.round((m.requests / kpis.total_requests) * 100)
                      : 0;
                  return (
                    <div key={m.model} className="space-y-1">
                      <div className="flex items-center justify-between">
                        <span className="font-mono font-semibold text-[var(--text-primary)]">
                          {m.model}
                        </span>
                        <span className="font-mono text-[11px] text-[var(--text-muted)]">
                          {m.requests} req ({pct}%) · ${m.cost_usd.toFixed(4)}
                        </span>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-muted)]">
                        <div
                          className="h-full rounded-full bg-violet-500"
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>
          <div className="mt-4 grid grid-cols-2 gap-2 border-t border-[var(--border-subtle)] pt-3 text-xs">
            <div>
              <div className="text-[10px] text-[var(--text-muted)]">Total Tokens</div>
              <div className="font-mono font-semibold text-[var(--text-primary)]">
                {kpis.total_tokens.toLocaleString()}
              </div>
            </div>
            <div className="text-right">
              <div className="text-[10px] text-[var(--text-muted)]">Verified Catalog</div>
              <div className="font-mono font-semibold text-emerald-500">
                {verifiedModelsCount}/{totalModelsCount}
              </div>
            </div>
          </div>
        </Card>

        <Card className="p-5">
          <div className="mb-3 flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                Latency Percentiles & Cache
              </h3>
              <p className="text-xs text-[var(--text-muted)]">End-to-end gateway timing</p>
            </div>
            <Badge variant="success">{kpis.success_rate_pct}% ok</Badge>
          </div>
          <div className="space-y-3 text-xs">
            {[
              { label: "p50 Median", val: kpis.latency_p50_ms, max: 3000, color: "bg-sky-500" },
              { label: "p95 Tail", val: kpis.latency_p95_ms, max: 5000, color: "bg-amber-500" },
              { label: "p99 Peak", val: kpis.latency_p99_ms, max: 5000, color: "bg-rose-500" }
            ].map((lat) => {
              const pct = Math.min(100, Math.round((lat.val / lat.max) * 100));
              return (
                <div key={lat.label} className="space-y-1">
                  <div className="flex justify-between text-[var(--text-secondary)]">
                    <span>{lat.label}</span>
                    <span className="font-mono font-semibold text-[var(--text-primary)]">
                      {lat.val} ms
                    </span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-muted)]">
                    <div className={`h-full rounded-full ${lat.color}`} style={{ width: `${pct}%` }} />
                  </div>
                </div>
              );
            })}
            <div className="mt-3 grid grid-cols-2 gap-2 pt-1">
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-2.5">
                <div className="text-[10px] text-[var(--text-muted)]">Cache Hit Rate</div>
                <div className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
                  {kpis.cache_hit_rate_pct}%
                </div>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-2.5">
                <div className="text-[10px] text-[var(--text-muted)]">Cost / 1K Tok</div>
                <div className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
                  $
                  {kpis.total_tokens > 0
                    ? ((kpis.actual_cost_usd / kpis.total_tokens) * 1000).toFixed(4)
                    : "0.0000"}
                </div>
              </div>
            </div>
          </div>
        </Card>
      </div>

      {/* Row 4: Top Callers + Recent Live Traces + Governance & Infra Health */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <Card className="p-5">
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">Top Callers</h3>
            <Badge variant="neutral">{callers.length} total</Badge>
          </div>
          <div className="space-y-2.5 text-xs">
            {callers.length === 0 ? (
              <div className="py-8 text-center text-[var(--text-muted)]">No callers yet.</div>
            ) : (
              callers.slice(0, 5).map((c) => (
                <div
                  key={`${c.virtual_key_id}-${c.user_id}`}
                  className="flex items-center justify-between rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-2"
                >
                  <div>
                    <div className="font-semibold text-[var(--text-primary)]">{c.user_id}</div>
                    <div className="text-[11px] text-[var(--text-muted)]">
                      {c.tenant_id} / {c.project_id} · {c.top_model ?? "—"}
                    </div>
                  </div>
                  <div className="text-right font-mono">
                    <div className="text-[var(--text-primary)]">{c.requests} req</div>
                    <div className="text-[11px] text-[var(--text-muted)]">
                      ${c.cost_used_usd.toFixed(4)}
                    </div>
                  </div>
                </div>
              ))
            )}
          </div>
        </Card>

        <Card className="p-5">
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">
              Recent Routed Traces
            </h3>
            <Badge variant="info">{traces.length} logged</Badge>
          </div>
          <div className="space-y-2.5 text-xs">
            {traces.length === 0 ? (
              <div className="py-8 text-center text-[var(--text-muted)]">No traces yet.</div>
            ) : (
              traces.slice(0, 5).map((t) => (
                <div
                  key={`${t.request_id}-${t.timestamp}`}
                  className="flex items-center justify-between rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-2"
                >
                  <div className="min-w-0 pr-2">
                    <div className="flex items-center gap-1.5">
                      <span className="font-semibold text-[var(--text-primary)]">{t.user_id}</span>
                      <span className="truncate font-mono text-[11px] text-[var(--accent-primary)]">
                        {t.model}
                      </span>
                    </div>
                    <div className="truncate text-[11px] text-[var(--text-muted)]">
                      {t.routed_task} · {t.routed_role}
                    </div>
                  </div>
                  <div className="shrink-0 text-right">
                    <Badge variant={t.status === "success" ? "success" : "danger"}>
                      {t.latency_ms.toFixed(0)} ms
                    </Badge>
                  </div>
                </div>
              ))
            )}
          </div>
        </Card>

        <Card className="flex flex-col justify-between p-5">
          <div>
            <div className="mb-3 flex items-center justify-between">
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                Governance & Infra Health
              </h3>
              <Badge variant={data.langfuse.configured ? "success" : "neutral"}>
                {data.langfuse.configured ? "Langfuse On" : "Local Mode"}
              </Badge>
            </div>
            <div className="grid grid-cols-2 gap-2.5 text-xs">
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <div className="text-[11px] text-[var(--text-muted)]">Connections</div>
                <div className="mt-1 text-lg font-semibold text-[var(--text-primary)]">
                  {connectionsCount}
                </div>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <div className="text-[11px] text-[var(--text-muted)]">Verified Models</div>
                <div className="mt-1 text-lg font-semibold text-emerald-500">
                  {verifiedModelsCount}
                  <span className="text-xs font-normal text-[var(--text-muted)]">
                    /{totalModelsCount}
                  </span>
                </div>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <div className="text-[11px] text-[var(--text-muted)]">Audit Events</div>
                <div className="mt-1 text-lg font-semibold text-[var(--text-primary)]">
                  {auditEventsCount}
                </div>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <div className="text-[11px] text-[var(--text-muted)]">Reservations</div>
                <div className="mt-1 text-lg font-semibold text-[var(--text-primary)]">
                  {Object.values(data.reservation_states).reduce((a, b) => a + b, 0)}
                </div>
              </div>
            </div>
          </div>

          <div className="mt-4 space-y-3 border-t border-[var(--border-subtle)] pt-3 text-xs">
            <div className="space-y-1">
              <div className="flex justify-between text-[11px]">
                <span className="text-[var(--text-muted)]">Gateway Success vs Errors</span>
                <span className="font-mono text-[var(--text-primary)]">
                  {kpis.success_count} ok / {kpis.error_count} err
                </span>
              </div>
              <div className="flex h-2 w-full overflow-hidden rounded-full bg-[var(--bg-muted)]">
                <div
                  className="h-full bg-emerald-500"
                  style={{ width: `${kpis.success_rate_pct}%` }}
                />
                <div
                  className="h-full bg-rose-500"
                  style={{ width: `${Math.max(0, 100 - kpis.success_rate_pct)}%` }}
                />
              </div>
            </div>
            {Object.keys(data.reservation_states).length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {Object.entries(data.reservation_states).map(([st, cnt]) => (
                  <Badge key={st} variant={st === "SETTLED" ? "success" : "info"}>
                    {st}: {cnt}
                  </Badge>
                ))}
              </div>
            )}
          </div>
        </Card>
      </div>
    </div>
  );
}
