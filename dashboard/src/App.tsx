import { useCallback, useEffect, useState } from "react";
import { SkeletonTheme } from "react-loading-skeleton";
import {
  FiActivity,
  FiCpu,
  FiDollarSign,
  FiGitBranch,
  FiGrid,
  FiLogOut,
  FiMoon,
  FiRefreshCw,
  FiShield,
  FiSun,
  FiUsers
} from "react-icons/fi";
import { TbRoute } from "react-icons/tb";
import { apiFetch, loadAuth, saveAuth, type AuthConfig } from "./api";
import { OverviewView } from "./components/OverviewView";
import { CallersView } from "./components/CallersView";
import { TracesView } from "./components/TracesView";
import { RoutingLabView } from "./components/RoutingLabView";
import { BillingView, ProvidersView, SecurityAuditView } from "./components/OpsViews";
import { Badge, Card, DashboardSkeleton } from "./components/ui";
import { useTheme } from "./theme";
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
  { id: "overview", label: "Overview", icon: <FiGrid className="h-4 w-4" /> },
  { id: "callers", label: "All Callers", icon: <FiUsers className="h-4 w-4" /> },
  { id: "traces", label: "Traces & Langfuse", icon: <FiActivity className="h-4 w-4" /> },
  { id: "routing", label: "Routing Lab", icon: <FiGitBranch className="h-4 w-4" /> },
  { id: "billing", label: "Billing & Ledger", icon: <FiDollarSign className="h-4 w-4" /> },
  { id: "providers", label: "Providers", icon: <FiCpu className="h-4 w-4" /> },
  { id: "security", label: "Security & Audit", icon: <FiShield className="h-4 w-4" /> }
];

export function App() {
  const { theme, toggleTheme } = useTheme();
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

  const themeToggleBtn = (
    <button
      type="button"
      onClick={toggleTheme}
      title={theme === "dark" ? "Switch to Cream White" : "Switch to Obsidian Dark"}
      className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] shadow-sm transition hover:border-[var(--border-strong)] hover:text-[var(--text-primary)]"
    >
      {theme === "dark" ? (
        <>
          <FiSun className="h-3.5 w-3.5 text-amber-400" /> Cream
        </>
      ) : (
        <>
          <FiMoon className="h-3.5 w-3.5 text-sky-600" /> Dark
        </>
      )}
    </button>
  );

  if (!auth) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center bg-[var(--bg-canvas)] p-4">
        <div className="mb-4 flex w-full max-w-md justify-end">{themeToggleBtn}</div>
        <Card className="w-full max-w-md p-7">
          <form onSubmit={handleLogin} className="space-y-5">
            <div className="flex items-center gap-3">
              <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-sky-500/15 text-[var(--accent-primary)]">
                <TbRoute className="h-6 w-6" />
              </div>
              <div>
                <h1 className="text-lg font-semibold text-[var(--text-primary)]">
                  LLM-Bifröst Control Plane
                </h1>
                <p className="text-xs text-[var(--text-muted)]">
                  Sign in with Management Key or OIDC Bearer JWT
                </p>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-1 text-xs">
              <button
                type="button"
                onClick={() => setLoginMode("admin_key")}
                className={`rounded-lg py-1.5 font-medium transition ${
                  loginMode === "admin_key"
                    ? "bg-sky-600 text-white shadow-sm"
                    : "text-[var(--text-muted)]"
                }`}
              >
                Management Key
              </button>
              <button
                type="button"
                onClick={() => setLoginMode("bearer")}
                className={`rounded-lg py-1.5 font-medium transition ${
                  loginMode === "bearer"
                    ? "bg-sky-600 text-white shadow-sm"
                    : "text-[var(--text-muted)]"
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
                loginMode === "admin_key" ? "X-Admin-Key (or 'dev' locally)" : "Bearer JWT"
              }
              className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3.5 py-2.5 text-sm text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
            />

            <button
              type="submit"
              className="w-full rounded-xl bg-sky-600 py-2.5 text-sm font-medium text-white shadow-sm transition hover:bg-sky-500"
            >
              Connect to Dashboard
            </button>
          </form>
        </Card>
      </div>
    );
  }

  return (
    <SkeletonTheme
      baseColor={theme === "dark" ? "#1a1d26" : "#ebe5d8"}
      highlightColor={theme === "dark" ? "#262b38" : "#f7f4ec"}
    >
      <div className="flex min-h-screen bg-[var(--bg-canvas)] text-[var(--text-primary)]">
        <aside className="hidden w-64 flex-col border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4 md:flex">
          <div className="mb-6 flex items-center justify-between px-2">
            <div className="flex items-center gap-2.5">
              <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-sky-500/15 text-[var(--accent-primary)]">
                <TbRoute className="h-5 w-5" />
              </div>
              <div>
                <div className="text-sm font-semibold tracking-tight text-[var(--text-primary)]">
                  LLM-Bifröst
                </div>
                <div className="text-[10px] font-medium text-[var(--text-muted)]">
                  Control Plane
                </div>
              </div>
            </div>
            <Badge variant="success">Live</Badge>
          </div>

          <nav className="flex-1 space-y-1">
            {NAV_ITEMS.map((item) => (
              <button
                key={item.id}
                onClick={() => setTab(item.id)}
                className={`flex w-full items-center gap-2.5 rounded-xl px-3 py-2.5 text-sm font-medium transition ${
                  tab === item.id
                    ? "bg-[var(--bg-card)] text-[var(--accent-primary)] shadow-sm ring-1 ring-[var(--border-subtle)]"
                    : "text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)] hover:text-[var(--text-primary)]"
                }`}
              >
                {item.icon}
                {item.label}
              </button>
            ))}
          </nav>

          <button
            onClick={handleLogout}
            className="mt-4 flex items-center gap-2 rounded-xl px-3 py-2 text-xs font-medium text-[var(--text-muted)] transition hover:bg-[var(--bg-elevated)] hover:text-[var(--text-primary)]"
          >
            <FiLogOut className="h-3.5 w-3.5" /> Disconnect
          </button>
        </aside>

        <div className="flex flex-1 flex-col">
          <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-[var(--bg-card)]/70 px-6 py-3.5 backdrop-blur-md">
            <div>
              <h2 className="text-base font-semibold text-[var(--text-primary)]">
                {NAV_ITEMS.find((n) => n.id === tab)?.label}
              </h2>
              <p className="text-[11px] text-[var(--text-muted)]">
                Multi-tenant routing, Langfuse traces, and financial governance
              </p>
            </div>
            <div className="flex items-center gap-2.5">
              {themeToggleBtn}
              <select
                value={windowHours}
                onChange={(e) => setWindowHours(Number(e.target.value))}
                className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] focus:outline-none"
              >
                <option value={1}>Last 1h</option>
                <option value={24}>Last 24h</option>
                <option value={168}>Last 7d</option>
              </select>
              <button
                onClick={refreshAll}
                disabled={loading}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] shadow-sm transition hover:border-[var(--border-strong)] hover:text-[var(--text-primary)]"
              >
                <FiRefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
                Refresh
              </button>
            </div>
          </header>

          <main className="flex-1 p-6">
            {error && (
              <div className="mb-4 rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-600 dark:text-rose-200">
                {error}
              </div>
            )}

            {loading && !overview ? (
              <DashboardSkeleton />
            ) : (
              <>
                {tab === "overview" && overview && (
                  <OverviewView
                    data={overview}
                    traces={traces}
                    callers={callers}
                    connectionsCount={connections.length}
                    verifiedModelsCount={
                      models.filter((m) => m.access_status === "VERIFIED").length
                    }
                    totalModelsCount={models.length}
                    auditEventsCount={auditEvents.length}
                  />
                )}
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
              </>
            )}
          </main>
        </div>
      </div>
    </SkeletonTheme>
  );
}
