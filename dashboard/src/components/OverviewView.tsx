import { useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Line,
  LineChart,
  Pie,
  PieChart,
  PolarAngleAxis,
  PolarGrid,
  Radar,
  RadarChart,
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
  FiLayers,
  FiUsers,
  FiZap
} from "react-icons/fi";
import type { CallerRecord, OverviewResponse, TraceItem } from "../types";
import { Badge, Card, SpotlightCard } from "./ui";
import { MiniSparkline, RadialRing, SegmentedBar, TooltipBox } from "./OverviewVariants";

type VariantId = "v1" | "v2" | "v3" | "v4" | "v5" | "v6" | "v7";

const VARIANTS: Array<{ id: VariantId; label: string; tag: string }> = [
  { id: "v1", label: "V1 · Bento Grid", tag: "Balanced" },
  { id: "v2", label: "V2 · Telemetry Pulse", tag: "SRE / SLO" },
  { id: "v3", label: "V3 · FinOps Cockpit", tag: "Spend" },
  { id: "v4", label: "V4 · Routing Radar", tag: "AI Mix" },
  { id: "v5", label: "V5 · Live Stream", tag: "Real-Time" },
  { id: "v6", label: "V6 · Compact NOC", tag: "Dense" },
  { id: "v7", label: "V7 · Editorial", tag: "Minimal" }
];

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
  const [variant, setVariant] = useState<VariantId>(() => {
    try {
      const saved = localStorage.getItem("llm_bifrost_overview_variant") as VariantId | null;
      if (saved && VARIANTS.some((v) => v.id === saved)) return saved;
    } catch {
      // ignore
    }
    return "v1";
  });

  function selectVariant(id: VariantId) {
    setVariant(id);
    try {
      localStorage.setItem("llm_bifrost_overview_variant", id);
    } catch {
      // ignore
    }
  }

  const { kpis } = data;
  const reqSpark = data.timeseries.map((t) => t.requests);
  const costSpark = data.timeseries.map((t) => t.cost_usd);
  const errSpark = data.timeseries.map((t) => t.errors);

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
  const radarData =
    data.tier_breakdown.length > 0
      ? data.tier_breakdown.map((t) => ({ tier: t.tier, count: t.count }))
      : [
          { tier: "economy", count: 0 },
          { tier: "balanced", count: 0 },
          { tier: "code", count: 0 },
          { tier: "reasoning", count: 0 }
        ];

  return (
    <div className="space-y-6">
      {/* Live Overview Variant Switcher */}
      <Card className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5">
        <div className="flex items-center gap-2 text-xs font-medium text-[var(--text-secondary)]">
          <FiLayers className="h-4 w-4 text-[var(--accent-primary)]" />
          <span>Overview Layout Variant</span>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {VARIANTS.map((v) => (
            <button
              key={v.id}
              type="button"
              onClick={() => selectVariant(v.id)}
              className={`rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
                variant === v.id
                  ? "bg-sky-600 text-white shadow-sm"
                  : "bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:bg-[var(--bg-muted)] hover:text-[var(--text-primary)]"
              }`}
            >
              {v.label}
            </button>
          ))}
        </div>
      </Card>

      {/* V1: Executive Bento Grid */}
      {variant === "v1" && (
        <div className="space-y-6">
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
                <Badge variant="info">Area</Badge>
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

            <Card className="p-5">
              <h3 className="mb-1 text-sm font-semibold text-[var(--text-primary)]">
                Routing Tier Split
              </h3>
              <p className="mb-3 text-xs text-[var(--text-muted)]">
                Query Analyzer tier distribution
              </p>
              <div className="h-52">
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie
                      data={data.tier_breakdown}
                      dataKey="count"
                      nameKey="tier"
                      innerRadius={50}
                      outerRadius={78}
                      paddingAngle={4}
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

            <Card className="p-5">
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
                  <div className="py-10 text-center text-[var(--text-muted)]">
                    No model dispatches yet.
                  </div>
                ) : (
                  data.top_models.slice(0, 5).map((m) => {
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
                          <span className="font-semibold text-[var(--text-primary)]">
                            {t.user_id}
                          </span>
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

            <Card className="p-5">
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
              {Object.keys(data.reservation_states).length > 0 && (
                <div className="mt-3 flex flex-wrap gap-1.5">
                  {Object.entries(data.reservation_states).map(([st, cnt]) => (
                    <Badge key={st} variant={st === "SETTLED" ? "success" : "info"}>
                      {st}: {cnt}
                    </Badge>
                  ))}
                </div>
              )}
            </Card>
          </div>
        </div>
      )}

      {/* V2: Telemetry Pulse & SLO Rings */}
      {variant === "v2" && (
        <div className="space-y-6">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <RadialRing
              label="Success SLO"
              valueText={`${kpis.success_rate_pct}%`}
              pct={kpis.success_rate_pct}
              color="#10b981"
            />
            <RadialRing
              label="Cache Hit Ratio"
              valueText={`${kpis.cache_hit_rate_pct}%`}
              pct={kpis.cache_hit_rate_pct}
              color="#0ea5e9"
            />
            <RadialRing
              label="p50 vs 3s Budget"
              valueText={`${kpis.latency_p50_ms} ms`}
              pct={Math.min(100, (kpis.latency_p50_ms / 3000) * 100)}
              color="#8b5cf6"
            />
            <RadialRing
              label="p95 vs 5s Ceiling"
              valueText={`${kpis.latency_p95_ms} ms`}
              pct={Math.min(100, (kpis.latency_p95_ms / 5000) * 100)}
              color="#f59e0b"
            />
          </div>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
            <Card className="p-5 lg:col-span-2">
              <h3 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">
                Composed Requests (Bar) vs. Spend (Line)
              </h3>
              <div className="h-64">
                <ResponsiveContainer width="100%" height="100%">
                  <ComposedChart data={data.timeseries}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                    <XAxis dataKey="bucket" tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                    <YAxis yAxisId="left" tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                    <YAxis
                      yAxisId="right"
                      orientation="right"
                      tick={{ fill: "var(--chart-axis)", fontSize: 11 }}
                    />
                    <Tooltip content={<TooltipBox />} />
                    <Bar
                      yAxisId="left"
                      dataKey="requests"
                      name="Requests"
                      fill="#0ea5e9"
                      radius={[6, 6, 0, 0]}
                    />
                    <Line
                      yAxisId="right"
                      type="monotone"
                      dataKey="cost_usd"
                      name="Spend ($)"
                      stroke="#f59e0b"
                      strokeWidth={2.5}
                    />
                  </ComposedChart>
                </ResponsiveContainer>
              </div>
            </Card>

            <Card className="p-5">
              <h3 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">
                Reservation & Infra Health
              </h3>
              <div className="space-y-3 text-xs">
                {Object.entries(data.reservation_states).map(([st, cnt]) => (
                  <div
                    key={st}
                    className="flex items-center justify-between rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3.5 py-2.5"
                  >
                    <span className="font-medium text-[var(--text-secondary)]">{st}</span>
                    <Badge variant={st === "SETTLED" ? "success" : "info"}>{cnt}</Badge>
                  </div>
                ))}
                <div className="flex items-center justify-between rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3.5 py-2.5">
                  <span className="font-medium text-[var(--text-secondary)]">Langfuse Sync</span>
                  <Badge variant={data.langfuse.configured ? "success" : "warning"}>
                    {data.langfuse.configured ? "Connected" : "Local"}
                  </Badge>
                </div>
              </div>
            </Card>
          </div>
        </div>
      )}

      {/* V3: FinOps Cockpit */}
      {variant === "v3" && (
        <div className="space-y-6">
          <SpotlightCard className="p-6">
            <div className="grid grid-cols-1 gap-6 md:grid-cols-3">
              <div>
                <div className="text-xs font-medium text-[var(--text-muted)]">
                  Settled Inference Spend
                </div>
                <div className="mt-1 text-3xl font-bold tracking-tight text-[var(--text-primary)]">
                  ${kpis.actual_cost_usd.toFixed(6)}
                </div>
                <div className="mt-1 text-xs text-emerald-500">
                  Across {kpis.total_requests} requests ({kpis.total_tokens.toLocaleString()} tokens)
                </div>
              </div>
              <div>
                <div className="text-xs font-medium text-[var(--text-muted)]">
                  Active Reserved Hold
                </div>
                <div className="mt-1 text-3xl font-bold tracking-tight text-amber-500">
                  ${kpis.reserved_cost_usd.toFixed(6)}
                </div>
                <div className="mt-1 text-xs text-[var(--text-muted)]">
                  Atomic IN_FLIGHT budget protection
                </div>
              </div>
              <div>
                <div className="text-xs font-medium text-[var(--text-muted)]">
                  Avg Cost / 1K Tokens
                </div>
                <div className="mt-1 text-3xl font-bold tracking-tight text-[var(--accent-primary)]">
                  $
                  {kpis.total_tokens > 0
                    ? ((kpis.actual_cost_usd / kpis.total_tokens) * 1000).toFixed(5)
                    : "0.00000"}
                </div>
                <div className="mt-1 text-xs text-[var(--text-muted)]">
                  Blended across {data.top_models.length} models
                </div>
              </div>
            </div>
          </SpotlightCard>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <Card className="p-5">
              <h3 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">
                Spend & Tokens by Model
              </h3>
              <div className="h-64">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={data.top_models} barSize={28}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                    <XAxis dataKey="model" tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                    <YAxis tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                    <Tooltip content={<TooltipBox />} />
                    <Bar dataKey="tokens" name="Tokens" fill="#8b5cf6" radius={[6, 6, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </Card>

            <Card className="p-5">
              <h3 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">
                Hourly Spend Burn (USD)
              </h3>
              <div className="h-64">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={data.timeseries}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                    <XAxis dataKey="bucket" tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                    <YAxis tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                    <Tooltip content={<TooltipBox />} />
                    <Line
                      type="monotone"
                      dataKey="cost_usd"
                      name="Cost ($)"
                      stroke="#10b981"
                      strokeWidth={3}
                      dot={{ r: 4 }}
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </Card>
          </div>
        </div>
      )}

      {/* V4: Routing Intelligence & Radar */}
      {variant === "v4" && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
          <Card className="p-5">
            <h3 className="mb-1 text-sm font-semibold text-[var(--text-primary)]">
              Tier Footprint Radar
            </h3>
            <p className="mb-3 text-xs text-[var(--text-muted)]">
              Balance across Economy, Balanced, Code, Reasoning
            </p>
            <div className="h-64">
              <ResponsiveContainer width="100%" height="100%">
                <RadarChart data={radarData}>
                  <PolarGrid stroke="var(--chart-grid)" />
                  <PolarAngleAxis
                    dataKey="tier"
                    tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
                  />
                  <Radar
                    name="Requests"
                    dataKey="count"
                    stroke="#0ea5e9"
                    fill="#0ea5e9"
                    fillOpacity={0.35}
                  />
                  <Tooltip content={<TooltipBox />} />
                </RadarChart>
              </ResponsiveContainer>
            </div>
          </Card>

          <Card className="p-5 lg:col-span-2">
            <h3 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">
              Routing Pipeline: Tier → Model Share
            </h3>
            <div className="mb-5">
              <SegmentedBar items={tierItems} colors={TIER_COLORS} />
            </div>
            <div className="space-y-3">
              {data.top_models.map((m) => {
                const pct =
                  kpis.total_requests > 0
                    ? Math.round((m.requests / kpis.total_requests) * 100)
                    : 0;
                return (
                  <div
                    key={m.model}
                    className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3"
                  >
                    <div className="mb-1.5 flex items-center justify-between text-xs">
                      <span className="font-mono font-semibold text-[var(--text-primary)]">
                        {m.model}
                      </span>
                      <span className="text-[var(--text-muted)]">
                        {m.requests} reqs ({pct}%) · {m.tokens} tok
                      </span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-[var(--bg-muted)]">
                      <div
                        className="h-full rounded-full bg-[var(--accent-primary)]"
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          </Card>
        </div>
      )}

      {/* V5: Live Stream & Activity Bento */}
      {variant === "v5" && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
          <div className="space-y-6 lg:col-span-2">
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              {kpiCards.slice(0, 4).map((k) => (
                <SpotlightCard key={k.title} className="p-4">
                  <div className="text-xs text-[var(--text-muted)]">{k.title}</div>
                  <div className="mt-1 text-xl font-semibold text-[var(--text-primary)]">
                    {k.value}
                  </div>
                </SpotlightCard>
              ))}
            </div>
            <Card className="p-5">
              <h3 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">
                Live Traffic & Cost Overlay
              </h3>
              <div className="h-60">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={data.timeseries}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                    <XAxis dataKey="bucket" tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                    <YAxis tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                    <Tooltip content={<TooltipBox />} />
                    <Area
                      type="monotone"
                      dataKey="requests"
                      name="Requests"
                      stroke="#10b981"
                      fill="#10b981"
                      fillOpacity={0.2}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            </Card>
          </div>

          <Card className="p-5">
            <div className="mb-3 flex items-center justify-between">
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">Recent Traces</h3>
              <Badge variant="success">Live</Badge>
            </div>
            <div className="space-y-2.5 text-xs">
              {traces.slice(0, 6).map((t) => (
                <div
                  key={`${t.request_id}-${t.timestamp}`}
                  className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-[var(--text-primary)]">{t.user_id}</span>
                    <span className="font-mono text-[11px] text-[var(--text-muted)]">
                      {t.latency_ms.toFixed(0)} ms
                    </span>
                  </div>
                  <div className="mt-1 flex items-center justify-between text-[11px]">
                    <span className="font-mono text-[var(--accent-primary)]">{t.model}</span>
                    <span className="text-[var(--text-muted)]">{t.routed_task}</span>
                  </div>
                </div>
              ))}
              {traces.length === 0 && (
                <div className="py-8 text-center text-[var(--text-muted)]">
                  No live traces yet.
                </div>
              )}
            </div>
          </Card>
        </div>
      )}

      {/* V6: Compact High-Density NOC */}
      {variant === "v6" && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
            {kpiCards.map((k) => (
              <Card key={k.title} className="px-3.5 py-2.5">
                <div className="text-[11px] text-[var(--text-muted)]">{k.title}</div>
                <div className="mt-0.5 flex items-center justify-between">
                  <span className="font-mono text-base font-bold text-[var(--text-primary)]">
                    {k.value}
                  </span>
                  <MiniSparkline values={k.spark} color={k.color} />
                </div>
              </Card>
            ))}
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <Card className="p-4">
              <div className="mb-2 text-xs font-semibold text-[var(--text-secondary)]">
                Requests / hr
              </div>
              <div className="h-44">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={data.timeseries}>
                    <XAxis dataKey="bucket" hide />
                    <Tooltip content={<TooltipBox />} />
                    <Bar dataKey="requests" name="Requests" fill="#0ea5e9" radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </Card>
            <Card className="p-4">
              <div className="mb-2 text-xs font-semibold text-[var(--text-secondary)]">
                Errors / hr
              </div>
              <div className="h-44">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={data.timeseries}>
                    <XAxis dataKey="bucket" hide />
                    <Tooltip content={<TooltipBox />} />
                    <Line
                      type="monotone"
                      dataKey="errors"
                      name="Errors"
                      stroke="#f43f5e"
                      strokeWidth={2}
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </Card>
            <Card className="p-4">
              <div className="mb-2 text-xs font-semibold text-[var(--text-secondary)]">
                Top Callers
              </div>
              <div className="space-y-2 text-xs">
                {callers.slice(0, 5).map((c) => (
                  <div
                    key={`${c.virtual_key_id}-${c.user_id}`}
                    className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-1.5"
                  >
                    <span className="font-medium text-[var(--text-primary)]">{c.user_id}</span>
                    <span className="font-mono text-[var(--text-muted)]">
                      {c.requests} req · ${c.cost_used_usd.toFixed(4)}
                    </span>
                  </div>
                ))}
              </div>
            </Card>
          </div>
          {errSpark.length === 0 && null}
        </div>
      )}

      {/* V7: Minimalist Editorial Showcase */}
      {variant === "v7" && (
        <div className="space-y-8">
          <div className="grid grid-cols-1 gap-6 md:grid-cols-3">
            <Card className="p-6">
              <div className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
                Throughput
              </div>
              <div className="mt-2 text-4xl font-light tracking-tight text-[var(--text-primary)]">
                {kpis.total_requests.toLocaleString()}
              </div>
              <div className="mt-2 text-xs text-[var(--text-secondary)]">
                {kpis.success_rate_pct}% healthy completions
              </div>
            </Card>
            <Card className="p-6">
              <div className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
                Settled Spend
              </div>
              <div className="mt-2 text-4xl font-light tracking-tight text-[var(--text-primary)]">
                ${kpis.actual_cost_usd.toFixed(4)}
              </div>
              <div className="mt-2 text-xs text-[var(--text-secondary)]">
                {kpis.total_tokens.toLocaleString()} total tokens billed
              </div>
            </Card>
            <Card className="p-6">
              <div className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
                Median Latency
              </div>
              <div className="mt-2 text-4xl font-light tracking-tight text-[var(--text-primary)]">
                {kpis.latency_p50_ms} <span className="text-lg text-[var(--text-muted)]">ms</span>
              </div>
              <div className="mt-2 text-xs text-[var(--text-secondary)]">
                p95 {kpis.latency_p95_ms} ms across {kpis.active_callers} callers
              </div>
            </Card>
          </div>

          <Card className="p-6">
            <div className="mb-4 flex items-center justify-between">
              <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                Tier Allocation
              </h3>
              <span className="text-xs text-[var(--text-muted)]">Last {data.window_hours}h</span>
            </div>
            <SegmentedBar items={tierItems} colors={TIER_COLORS} />
          </Card>

          <Card className="p-6">
            <h3 className="mb-4 text-sm font-semibold text-[var(--text-primary)]">
              Traffic Curve
            </h3>
            <div className="h-64">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={data.timeseries}>
                  <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                  <XAxis dataKey="bucket" tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                  <YAxis tick={{ fill: "var(--chart-axis)", fontSize: 11 }} />
                  <Tooltip content={<TooltipBox />} />
                  <Line
                    type="monotone"
                    dataKey="requests"
                    name="Requests"
                    stroke="var(--accent-primary)"
                    strokeWidth={2.5}
                    dot={false}
                  />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </Card>
        </div>
      )}
    </div>
  );
}
