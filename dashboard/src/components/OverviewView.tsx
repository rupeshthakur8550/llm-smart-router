import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis
} from "recharts";
import { Activity, AlertTriangle, Coins, Cpu, Gauge, Users } from "lucide-react";
import type { OverviewResponse } from "../types";

const TIER_COLORS: Record<string, string> = {
  economy: "#38bdf8",
  balanced: "#a78bfa",
  code: "#34d399",
  reasoning: "#f59e0b"
};

function KpiCard({
  title,
  value,
  sub,
  icon
}: {
  title: string;
  value: string;
  sub: string;
  icon: React.ReactNode;
}) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 shadow-sm">
      <div className="flex items-center justify-between text-xs font-medium text-slate-400">
        <span>{title}</span>
        <span className="text-sky-400">{icon}</span>
      </div>
      <div className="mt-2 text-2xl font-semibold tracking-tight text-slate-50">{value}</div>
      <div className="mt-1 text-xs text-slate-400">{sub}</div>
    </div>
  );
}

export function OverviewView({ data }: { data: OverviewResponse }) {
  const { kpis } = data;
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        <KpiCard
          title="Total Requests"
          value={kpis.total_requests.toLocaleString()}
          sub={`${kpis.success_count.toLocaleString()} ok · ${kpis.error_count} err`}
          icon={<Activity className="h-4 w-4" />}
        />
        <KpiCard
          title="Success Rate"
          value={`${kpis.success_rate_pct}%`}
          sub={`Cache hit ${kpis.cache_hit_rate_pct}%`}
          icon={<AlertTriangle className="h-4 w-4" />}
        />
        <KpiCard
          title="Settled Spend"
          value={`$${kpis.actual_cost_usd.toFixed(4)}`}
          sub={`$${kpis.reserved_cost_usd.toFixed(4)} reserved`}
          icon={<Coins className="h-4 w-4" />}
        />
        <KpiCard
          title="Total Tokens"
          value={kpis.total_tokens.toLocaleString()}
          sub={`Last ${data.window_hours}h`}
          icon={<Cpu className="h-4 w-4" />}
        />
        <KpiCard
          title="Latency (p50 / p95)"
          value={`${kpis.latency_p50_ms} ms`}
          sub={`p95 ${kpis.latency_p95_ms} ms · p99 ${kpis.latency_p99_ms} ms`}
          icon={<Gauge className="h-4 w-4" />}
        />
        <KpiCard
          title="Active Callers"
          value={kpis.active_callers.toLocaleString()}
          sub={data.langfuse.configured ? "Langfuse Connected" : "Langfuse Not Configured"}
          icon={<Users className="h-4 w-4" />}
        />
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 lg:col-span-2">
          <h3 className="mb-3 text-sm font-semibold text-slate-200">
            Request Throughput & Errors
          </h3>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={data.timeseries}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis dataKey="bucket" tick={{ fill: "#94a3b8", fontSize: 11 }} />
                <YAxis tick={{ fill: "#94a3b8", fontSize: 11 }} />
                <Tooltip
                  contentStyle={{
                    backgroundColor: "#0f172a",
                    borderColor: "#334155",
                    color: "#f8fafc"
                  }}
                />
                <Area
                  type="monotone"
                  dataKey="requests"
                  stroke="#38bdf8"
                  fill="#38bdf8"
                  fillOpacity={0.2}
                />
                <Area
                  type="monotone"
                  dataKey="errors"
                  stroke="#f43f5e"
                  fill="#f43f5e"
                  fillOpacity={0.25}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <h3 className="mb-3 text-sm font-semibold text-slate-200">Routing Tier Distribution</h3>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie
                  data={data.tier_breakdown}
                  dataKey="count"
                  nameKey="tier"
                  innerRadius={52}
                  outerRadius={82}
                  paddingAngle={3}
                >
                  {data.tier_breakdown.map((entry) => (
                    <Cell
                      key={entry.tier}
                      fill={TIER_COLORS[entry.tier] ?? "#64748b"}
                    />
                  ))}
                </Pie>
                <Tooltip
                  contentStyle={{
                    backgroundColor: "#0f172a",
                    borderColor: "#334155",
                    color: "#f8fafc"
                  }}
                />
              </PieChart>
            </ResponsiveContainer>
          </div>
          <div className="mt-2 flex flex-wrap gap-3 text-xs text-slate-300">
            {data.tier_breakdown.map((t) => (
              <span key={t.tier} className="inline-flex items-center gap-1.5">
                <span
                  className="h-2.5 w-2.5 rounded-full"
                  style={{ backgroundColor: TIER_COLORS[t.tier] ?? "#64748b" }}
                />
                {t.tier}: {t.count}
              </span>
            ))}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <h3 className="mb-3 text-sm font-semibold text-slate-200">Top Models by Requests</h3>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={data.top_models} layout="vertical">
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis type="number" tick={{ fill: "#94a3b8", fontSize: 11 }} />
                <YAxis
                  dataKey="model"
                  type="category"
                  width={130}
                  tick={{ fill: "#cbd5e1", fontSize: 11 }}
                />
                <Tooltip
                  contentStyle={{
                    backgroundColor: "#0f172a",
                    borderColor: "#334155",
                    color: "#f8fafc"
                  }}
                />
                <Bar dataKey="requests" fill="#818cf8" radius={[0, 4, 4, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <h3 className="mb-3 text-sm font-semibold text-slate-200">Reservation State Summary</h3>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            {Object.entries(data.reservation_states).length === 0 ? (
              <div className="col-span-full py-8 text-center text-sm text-slate-500">
                No reservation records in window.
              </div>
            ) : (
              Object.entries(data.reservation_states).map(([st, count]) => (
                <div
                  key={st}
                  className="rounded-lg border border-slate-800 bg-slate-950/60 p-3"
                >
                  <div className="text-xs font-medium text-slate-400">{st}</div>
                  <div className="mt-1 text-xl font-semibold text-slate-100">{count}</div>
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
