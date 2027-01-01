import {
  Area,
  AreaChart,
  Bar,
  BarChart,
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
import type { OverviewResponse } from "../types";
import { Badge, Card, SpotlightCard } from "./ui";

const TIER_COLORS: Record<string, string> = {
  economy: "#0ea5e9",
  balanced: "#8b5cf6",
  code: "#10b981",
  reasoning: "#f59e0b"
};

function TooltipBox({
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

export function OverviewView({ data }: { data: OverviewResponse }) {
  const { kpis } = data;
  const kpiCards = [
    {
      title: "Total Requests",
      value: kpis.total_requests.toLocaleString(),
      sub: `${kpis.success_count} ok · ${kpis.error_count} errors`,
      icon: <FiActivity className="h-4 w-4 text-sky-500" />
    },
    {
      title: "Success Rate",
      value: `${kpis.success_rate_pct}%`,
      sub: `Cache hit ${kpis.cache_hit_rate_pct}%`,
      icon: <FiCheckCircle className="h-4 w-4 text-emerald-500" />
    },
    {
      title: "Settled Spend",
      value: `$${kpis.actual_cost_usd.toFixed(4)}`,
      sub: `$${kpis.reserved_cost_usd.toFixed(4)} reserved`,
      icon: <FiDollarSign className="h-4 w-4 text-amber-500" />
    },
    {
      title: "Total Tokens",
      value: kpis.total_tokens.toLocaleString(),
      sub: `Window: ${data.window_hours}h`,
      icon: <FiCpu className="h-4 w-4 text-violet-500" />
    },
    {
      title: "Latency p50 / p95",
      value: `${kpis.latency_p50_ms} ms`,
      sub: `p95 ${kpis.latency_p95_ms} ms · p99 ${kpis.latency_p99_ms} ms`,
      icon: <FiZap className="h-4 w-4 text-cyan-500" />
    },
    {
      title: "Active Callers",
      value: kpis.active_callers.toLocaleString(),
      sub: data.langfuse.configured ? "Langfuse Connected" : "Local Telemetry Active",
      icon: <FiUsers className="h-4 w-4 text-indigo-500" />
    }
  ];

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        {kpiCards.map((k) => (
          <SpotlightCard key={k.title} className="p-4">
            <div className="flex items-center justify-between text-xs font-medium text-[var(--text-muted)]">
              <span>{k.title}</span>
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--bg-muted)]">
                {k.icon}
              </span>
            </div>
            <div className="mt-2.5 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
              {k.value}
            </div>
            <div className="mt-1 text-[11px] text-[var(--text-muted)]">{k.sub}</div>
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
                Hourly gateway completions vs. failures
              </p>
            </div>
            <Badge variant="info">Live</Badge>
          </div>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={data.timeseries}>
                <defs>
                  <linearGradient id="reqGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#0ea5e9" stopOpacity={0.35} />
                    <stop offset="95%" stopColor="#0ea5e9" stopOpacity={0.0} />
                  </linearGradient>
                  <linearGradient id="errGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#f43f5e" stopOpacity={0.35} />
                    <stop offset="95%" stopColor="#f43f5e" stopOpacity={0.0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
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
                  stroke="#0ea5e9"
                  strokeWidth={2}
                  fill="url(#reqGrad)"
                />
                <Area
                  type="monotone"
                  name="Errors"
                  dataKey="errors"
                  stroke="#f43f5e"
                  strokeWidth={2}
                  fill="url(#errGrad)"
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </Card>

        <Card className="p-5">
          <div className="mb-4">
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">
              Routing Tier Distribution
            </h3>
            <p className="text-xs text-[var(--text-muted)]">
              Model tiers selected by Query Analyzer
            </p>
          </div>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie
                  data={data.tier_breakdown}
                  dataKey="count"
                  nameKey="tier"
                  innerRadius={52}
                  outerRadius={82}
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
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            {data.tier_breakdown.map((t) => (
              <span
                key={t.tier}
                className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 py-1 text-xs text-[var(--text-secondary)]"
              >
                <span
                  className="h-2 w-2 rounded-full"
                  style={{ backgroundColor: TIER_COLORS[t.tier] ?? "#64748b" }}
                />
                {t.tier}: <strong>{t.count}</strong>
              </span>
            ))}
          </div>
        </Card>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <Card className="p-5">
          <div className="mb-4">
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">
              Top Models by Volume
            </h3>
            <p className="text-xs text-[var(--text-muted)]">
              Dispatched completions across verified models
            </p>
          </div>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={data.top_models} layout="vertical" barSize={18}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis
                  type="number"
                  tick={{ fill: "var(--chart-axis)", fontSize: 11 }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis
                  dataKey="model"
                  type="category"
                  width={135}
                  tick={{ fill: "var(--text-secondary)", fontSize: 11 }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip content={<TooltipBox />} />
                <Bar dataKey="requests" name="Requests" fill="#8b5cf6" radius={[0, 6, 6, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Card>

        <Card className="p-5">
          <div className="mb-4">
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">
              Spend Burn Trend (USD)
            </h3>
            <p className="text-xs text-[var(--text-muted)]">
              Settled cost per hour across all callers
            </p>
          </div>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={data.timeseries}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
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
                <Line
                  type="monotone"
                  name="Cost ($)"
                  dataKey="cost_usd"
                  stroke="#10b981"
                  strokeWidth={2.5}
                  dot={{ r: 3, fill: "#10b981" }}
                  activeDot={{ r: 5 }}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </Card>
      </div>
    </div>
  );
}
