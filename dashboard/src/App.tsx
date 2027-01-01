import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  Coins,
  Cpu,
  GitBranch,
  LayoutDashboard,
  LogOut,
  RefreshCw,
  ShieldCheck,
  Users,
  Waypoints
} from "lucide-react";
import { apiFetch, loadAuth, saveAuth, type AuthConfig } from "./api";
import { OverviewView } from "./components/OverviewView";
import { CallersView } from "./components/CallersView";
import { TracesView } from "./components/TracesView";
import { RoutingLabView } from "./components/RoutingLabView";
import { BillingView, ProvidersView, SecurityAuditView } from "./components/OpsViews";
import type { CallerRecord, OverviewResponse, TraceItem } from "./types";

type TabId =
  | "overview"
  | "callers"
  | "traces"
  | "routing"
  | "billing"
  | "providers"
  | "security";

const NAV_ITEMS: Array<{ id: TabId; label: string; icon: React.ReactNode }> = [
  { id: "overview", label: "Overview", icon: <LayoutDashboard className="h-4 w-4" /> },
  { id: "callers", label: "All Callers", icon: <Users className="h-4 w-4" /> },
  { id: "traces", label: "Traces & Langfuse", icon: <Activity className="h-4 w-4" /> },
  { id: "routing", label: "Routing Lab", icon: <GitBranch className="h-4 w-4" /> },
  { id: "billing", label: "Billing & Ledger", icon: <Coins className="h-4 w-4" /> },
  { id: "providers", label: "Providers", icon: <Cpu className="h-4 w-4" /> },
  { id: "security", label: "Security & Audit", icon: <ShieldCheck className="h-4 w-4" /> }
];

export function App() {
  const [auth, setAuth] = useState<AuthConfig | null>(() => loadAuth());
  const [loginMode, setLoginMode] = useState<"admin_key" | "bearer">("admin_key");
  const [tokenInput, setTokenInput] = useState("");
  const [tab, setTab] = useState<TabId>("overview");
  const [windowHours, setWindowHours] = useState(24);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [callers, setCallers] = useState<CallerRecord[]>([]);
  const [traces, setTraces] = useState<TraceItem[]>([]);
  const [langfuseConfigured, setLangfuseConfigured] = useState(false);
  const [billing, setBilling] = useState<{
    summary: Array<{ status: string; count: number; reserved_usd: number }>;
    reservations: Array<Record<string, unknown>>;
  }>({ summary: [], reservations: [] });
  const [connections, setConnections] = useState<Array<Record<string, unknown>>>([]);
  const [models, setModels] = useState<Array<Record<string, unknown>>>([]);
  const [auditEvents, setAuditEvents] = useState<Array<Record<string, unknown>>>([]);

  const refreshAll = useCallback(async () => {
    if (!auth) return;
    setLoading(true);
    setError(null);
    try {
      const [ov, cal, tr, bil, conns, mods, aud] = await Promise.all([
        apiFetch<OverviewResponse>(`/api/v1/admin/overview?window_hours=${windowHours}`, auth),
        apiFetch<{ callers: CallerRecord[] }>("/api/v1/admin/callers", auth),
        apiFetch<{ traces: TraceItem[]; langfuse_configured: boolean }>(
          "/api/v1/admin/traces?limit=150",
          auth
        ),
        apiFetch<{
          summary: Array<{ status: string; count: number; reserved_usd: number }>;
          reservations: Array<Record<string, unknown>>;
        }>("/api/v1/admin/billing/reconciliation", auth),
        apiFetch<Array<Record<string, unknown>>>("/api/v1/connections", auth),
        apiFetch<Array<Record<string, unknown>>>("/api/v1/models", auth),
        apiFetch<Array<Record<string, unknown>>>("/api/v1/audit-events", auth)
      ]);
      setOverview(ov);
      setCallers(cal.callers);
      setTraces(tr.traces);
      setLangfuseConfigured(tr.langfuse_configured);
      setBilling(bil);
      setConnections(conns);
      setModels(mods);
      setAuditEvents(aud);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load dashboard data");
    } finally {
      setLoading(false);
    }
  }, [auth, windowHours]);

  useEffect(() => {
    refreshAll();
  }, [refreshAll]);

  function handleLogin(e: React.FormEvent) {
    e.preventDefault();
    if (!tokenInput.trim()) return;
    const next: AuthConfig = { mode: loginMode, token: tokenInput.trim() };
    saveAuth(next);
    setAuth(next);
    setTokenInput("");
  }

  function handleLogout() {
    saveAuth(null);
    setAuth(null);
    setOverview(null);
  }

  if (!auth) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 p-4">
        <form
          onSubmit={handleLogin}
          className="w-full max-w-md space-y-5 rounded-2xl border border-slate-800 bg-slate-900/80 p-7 shadow-xl"
        >
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-sky-500/20 text-sky-400">
              <Waypoints className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-lg font-semibold text-slate-100">LLM-Bifröst Control Plane</h1>
              <p className="text-xs text-slate-400">
                Sign in with Management Key or OIDC Bearer JWT
              </p>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 rounded-lg bg-slate-950 p-1 text-xs">
            <button
              type="button"
              onClick={() => setLoginMode("admin_key")}
              className={`rounded-md py-1.5 font-medium ${
                loginMode === "admin_key" ? "bg-sky-600 text-white" : "text-slate-400"
              }`}
            >
              Management Key
            </button>
            <button
              type="button"
              onClick={() => setLoginMode("bearer")}
              className={`rounded-md py-1.5 font-medium ${
                loginMode === "bearer" ? "bg-sky-600 text-white" : "text-slate-400"
              }`}
            >
              OIDC Bearer JWT
            </button>
          </div>

          <input
            type="password"
            value={tokenInput}
            onChange={(e) => setTokenInput(e.target.value)}
            placeholder={
              loginMode === "admin_key" ? "X-Admin-Key (MANAGEMENT_API_KEY)" : "Bearer JWT"
            }
            className="w-full rounded-lg border border-slate-800 bg-slate-950 px-3.5 py-2.5 text-sm text-slate-100 focus:border-sky-500 focus:outline-none"
          />

          <button
            type="submit"
            className="w-full rounded-lg bg-sky-600 py-2.5 text-sm font-medium text-white hover:bg-sky-500"
          >
            Connect to Dashboard
          </button>
        </form>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen bg-slate-950 text-slate-100">
      <aside className="hidden w-60 flex-col border-r border-slate-800 bg-slate-900/50 p-4 md:flex">
        <div className="mb-6 flex items-center gap-2.5 px-2">
          <Waypoints className="h-5 w-5 text-sky-400" />
          <span className="text-base font-semibold tracking-tight">LLM-Bifröst</span>
        </div>

        <nav className="flex-1 space-y-1">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              onClick={() => setTab(item.id)}
              className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition ${
                tab === item.id
                  ? "bg-sky-500/15 text-sky-300"
                  : "text-slate-400 hover:bg-slate-800/60 hover:text-slate-100"
              }`}
            >
              {item.icon}
              {item.label}
            </button>
          ))}
        </nav>

        <button
          onClick={handleLogout}
          className="mt-4 flex items-center gap-2 rounded-lg px-3 py-2 text-xs text-slate-400 hover:bg-slate-800 hover:text-slate-200"
        >
          <LogOut className="h-3.5 w-3.5" /> Disconnect
        </button>
      </aside>

      <div className="flex flex-1 flex-col">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-slate-900/30 px-6 py-3.5">
          <h2 className="text-base font-semibold text-slate-100">
            {NAV_ITEMS.find((n) => n.id === tab)?.label}
          </h2>
          <div className="flex items-center gap-3">
            <select
              value={windowHours}
              onChange={(e) => setWindowHours(Number(e.target.value))}
              className="rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-200"
            >
              <option value={1}>Last 1h</option>
              <option value={24}>Last 24h</option>
              <option value={168}>Last 7d</option>
            </select>
            <button
              onClick={refreshAll}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Refresh
            </button>
          </div>
        </header>

        <main className="flex-1 p-6">
          {error && (
            <div className="mb-4 rounded-lg border border-rose-800/70 bg-rose-950/40 px-4 py-3 text-xs text-rose-200">
              {error}
            </div>
          )}

          {tab === "overview" && overview && <OverviewView data={overview} />}
          {tab === "callers" && (
            <CallersView callers={callers} auth={auth} onRefresh={refreshAll} />
          )}
          {tab === "traces" && (
            <TracesView
              traces={traces}
              langfuseConfigured={langfuseConfigured}
              auth={auth}
            />
          )}
          {tab === "routing" && <RoutingLabView auth={auth} />}
          {tab === "billing" && <BillingView billing={billing} />}
          {tab === "providers" && (
            <ProvidersView connections={connections} models={models} />
          )}
          {tab === "security" && <SecurityAuditView events={auditEvents} />}
        </main>
      </div>
    </div>
  );
}
