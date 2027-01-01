import { useCallback, useEffect, useState } from "react";
import { SkeletonTheme } from "react-loading-skeleton";
import {
  FiActivity,
  FiChevronDown,
  FiChevronUp,
  FiCpu,
  FiDollarSign,
  FiGitBranch,
  FiGrid,
  FiLogOut,
  FiMoon,
  FiRefreshCw,
  FiShield,
  FiSidebar,
  FiSun,
  FiUsers
} from "react-icons/fi";
import { FiX } from "react-icons/fi";
import { BifrostLogo, LOGO_VARIANTS, type LogoVariant } from "./components/BifrostLogo";
import { apiFetch, loadAuth, saveAuth, type AuthConfig } from "./api";
import { OverviewView } from "./components/OverviewView";
import { CallersView } from "./components/CallersView";
import { TracesView } from "./components/TracesView";
import { RoutingLabView } from "./components/RoutingLabView";
import { BillingView, ProvidersView, SecurityAuditView } from "./components/OpsViews";
import { Card, DashboardSkeleton } from "./components/ui";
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

interface NavItem {
  id: TabId;
  label: string;
  icon: React.ReactNode;
}

const NAV_GROUPS: Array<{ key: string; title: string; items: NavItem[] }> = [
  {
    key: "observability",
    title: "OBSERVABILITY",
    items: [
      { id: "callers", label: "All Callers", icon: <FiUsers className="h-4 w-4 shrink-0" /> },
      { id: "traces", label: "Traces & Langfuse", icon: <FiActivity className="h-4 w-4 shrink-0" /> },
      { id: "routing", label: "Routing Lab", icon: <FiGitBranch className="h-4 w-4 shrink-0" /> }
    ]
  },
  {
    key: "governance",
    title: "GOVERNANCE",
    items: [
      { id: "billing", label: "Billing & Ledger", icon: <FiDollarSign className="h-4 w-4 shrink-0" /> },
      { id: "providers", label: "Providers", icon: <FiCpu className="h-4 w-4 shrink-0" /> },
      { id: "security", label: "Security & Audit", icon: <FiShield className="h-4 w-4 shrink-0" /> }
    ]
  }
];

const ALL_LABELS: Record<TabId, string> = {
  overview: "Dashboard",
  callers: "All Callers",
  traces: "Traces & Langfuse",
  routing: "Routing Lab",
  billing: "Billing & Ledger",
  providers: "Providers",
  security: "Security & Audit"
};

export function App() {
  const { theme, toggleTheme } = useTheme();
  const [auth, setAuth] = useState<AuthConfig | null>(() => loadAuth());
  const [loginMode, setLoginMode] = useState<"admin_key" | "bearer">("admin_key");
  const [tokenInput, setTokenInput] = useState("");
  const [tab, setTab] = useState<TabId>("overview");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [logoVariant, setLogoVariant] = useState<LogoVariant>(() => {
    try {
      const saved = localStorage.getItem("llm_bifrost_logo_variant") as LogoVariant | null;
      if (saved && LOGO_VARIANTS.some((v) => v.id === saved)) return saved;
    } catch {
      // ignore
    }
    return "v2";
  });
  const [logoModalOpen, setLogoModalOpen] = useState(false);
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({
    observability: true,
    governance: true,
    space: false
  });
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

  function selectLogo(v: LogoVariant) {
    setLogoVariant(v);
    try {
      localStorage.setItem("llm_bifrost_logo_variant", v);
    } catch {
      // ignore
    }
  }

  function toggleGroup(key: string) {
    setOpenGroups((prev) => ({ ...prev, [key]: !prev[key] }));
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
            <div className="flex items-center gap-3.5">
              <BifrostLogo variant={logoVariant} className="h-12 w-12 shrink-0" />
              <div>
                <h1 className="font-display flex items-center gap-2 text-xl font-bold tracking-tight text-[var(--text-primary)]">
                  <span className="rounded-md bg-[var(--bg-muted)] px-1.5 py-0.5 font-mono text-[11px] font-semibold uppercase tracking-widest text-[var(--text-secondary)]">
                    LLM
                  </span>
                  <span className="bg-gradient-to-r from-violet-500 via-sky-500 to-emerald-500 bg-clip-text text-transparent">
                    Bifröst
                  </span>
                </h1>
                <p className="mt-0.5 text-xs text-[var(--text-muted)]">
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
      {/* Fixed viewport shell: sidebar stays fixed, only right main scrolls */}
      <div className="flex h-screen overflow-hidden bg-[var(--bg-canvas)] text-[var(--text-primary)]">
        <aside
          className={`hidden h-screen shrink-0 flex-col border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)] transition-all duration-200 md:flex ${
            sidebarCollapsed ? "w-[72px]" : "w-64"
          }`}
        >
          {/* Brand + Collapse Toggle */}
          <div
            className={`flex h-16 shrink-0 items-center border-b border-[var(--border-subtle)] ${
              sidebarCollapsed ? "justify-center px-2" : "justify-between px-4"
            }`}
          >
            {!sidebarCollapsed && (
              <button
                type="button"
                onClick={() => setLogoModalOpen(true)}
                title="Click to preview 6 logo variants"
                className="flex items-center gap-2.5 text-left transition hover:opacity-85"
              >
                <BifrostLogo variant={logoVariant} className="h-8 w-8 shrink-0" />
                <div className="leading-none">
                  <div className="font-display flex items-center gap-1.5 text-[17px] font-bold tracking-tight">
                    <span className="rounded bg-[var(--bg-muted)] px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-widest text-[var(--text-secondary)]">
                      LLM
                    </span>
                    <span className="bg-gradient-to-r from-violet-500 via-sky-500 to-emerald-500 bg-clip-text text-transparent">
                      Bifröst
                    </span>
                  </div>
                  <div className="mt-1 font-mono text-[9px] uppercase tracking-[0.2em] text-[var(--text-muted)]">
                    Smart Router
                  </div>
                </div>
              </button>
            )}
            <button
              type="button"
              onClick={() => setSidebarCollapsed((c) => !c)}
              title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-[var(--text-muted)] transition hover:bg-[var(--bg-muted)] hover:text-[var(--text-primary)]"
            >
              <FiSidebar className="h-4 w-4" />
            </button>
          </div>

          {/* Scrollable Sidebar Nav */}
          <div className="flex-1 overflow-y-auto px-3 py-4">
            {/* Primary Dashboard Pill */}
            <button
              type="button"
              onClick={() => setTab("overview")}
              className={`flex w-full items-center gap-3 rounded-xl px-3.5 py-2.5 text-sm font-medium transition ${
                tab === "overview"
                  ? "bg-[var(--bg-card)] text-[var(--text-primary)] shadow-sm ring-1 ring-[var(--border-subtle)]"
                  : "text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)] hover:text-[var(--text-primary)]"
              } ${sidebarCollapsed ? "justify-center px-0" : ""}`}
            >
              <FiGrid className="h-4 w-4 shrink-0" />
              {!sidebarCollapsed && <span>Dashboard</span>}
            </button>

            <div className="my-4 border-t border-[var(--border-subtle)]" />

            {/* Accordion Groups */}
            <div className="space-y-4">
              {NAV_GROUPS.map((group) => {
                const isOpen = openGroups[group.key] ?? true;
                return (
                  <div key={group.key} className="border-b border-[var(--border-subtle)] pb-3">
                    {!sidebarCollapsed && (
                      <button
                        type="button"
                        onClick={() => toggleGroup(group.key)}
                        className="mb-2 flex w-full items-center justify-between px-2 text-[11px] font-semibold tracking-wider text-[var(--text-muted)] transition hover:text-[var(--text-primary)]"
                      >
                        <span>{group.title}</span>
                        {isOpen ? (
                          <FiChevronUp className="h-3.5 w-3.5" />
                        ) : (
                          <FiChevronDown className="h-3.5 w-3.5" />
                        )}
                      </button>
                    )}

                    {(isOpen || sidebarCollapsed) && (
                      <div className="space-y-1">
                        {group.items.map((item) => (
                          <button
                            key={item.id}
                            type="button"
                            onClick={() => setTab(item.id)}
                            title={sidebarCollapsed ? item.label : undefined}
                            className={`flex w-full items-center gap-3 rounded-xl px-3 py-2 text-sm transition ${
                              tab === item.id
                                ? "bg-[var(--bg-card)] font-medium text-[var(--accent-primary)] shadow-sm ring-1 ring-[var(--border-subtle)]"
                                : "text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)] hover:text-[var(--text-primary)]"
                            } ${sidebarCollapsed ? "justify-center px-0" : ""}`}
                          >
                            {item.icon}
                            {!sidebarCollapsed && <span className="truncate">{item.label}</span>}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}

              {/* Collapsible MY SPACE group matching reference */}
              <div>
                {!sidebarCollapsed && (
                  <button
                    type="button"
                    onClick={() => toggleGroup("space")}
                    className="mb-2 flex w-full items-center justify-between px-2 text-[11px] font-semibold tracking-wider text-[var(--text-muted)] transition hover:text-[var(--text-primary)]"
                  >
                    <span>MY SPACE</span>
                    {openGroups.space ? (
                      <FiChevronUp className="h-3.5 w-3.5" />
                    ) : (
                      <FiChevronDown className="h-3.5 w-3.5" />
                    )}
                  </button>
                )}
                {(openGroups.space || sidebarCollapsed) && (
                  <button
                    type="button"
                    onClick={handleLogout}
                    title={sidebarCollapsed ? "Disconnect" : undefined}
                    className={`flex w-full items-center gap-3 rounded-xl px-3 py-2 text-sm text-[var(--text-muted)] transition hover:bg-[var(--bg-elevated)] hover:text-[var(--text-primary)] ${
                      sidebarCollapsed ? "justify-center px-0" : ""
                    }`}
                  >
                    <FiLogOut className="h-4 w-4 shrink-0" />
                    {!sidebarCollapsed && <span>Disconnect</span>}
                  </button>
                )}
              </div>
            </div>
          </div>
        </aside>

        {/* Right Column: Sticky Header + Independently Scrollable Main */}
        <div className="flex flex-1 flex-col overflow-hidden">
          <header className="flex h-16 shrink-0 flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-[var(--bg-card)]/80 px-6 backdrop-blur-md">
            <div className="flex items-center gap-3.5">
              {sidebarCollapsed && (
                <button
                  type="button"
                  onClick={() => setLogoModalOpen(true)}
                  title="Click to preview 6 logo variants"
                  className="flex items-center gap-2 border-r border-[var(--border-subtle)] pr-3.5 transition hover:opacity-85"
                >
                  <BifrostLogo variant={logoVariant} className="h-8 w-8 shrink-0" />
                  <span className="font-display hidden text-sm font-bold tracking-tight sm:inline">
                    <span className="bg-gradient-to-r from-violet-500 via-sky-500 to-emerald-500 bg-clip-text text-transparent">
                      Bifröst
                    </span>
                  </span>
                </button>
              )}
              <div>
                <h2 className="text-base font-semibold text-[var(--text-primary)]">
                  {ALL_LABELS[tab]}
                </h2>
                <p className="text-[11px] text-[var(--text-muted)]">
                  Multi-tenant routing, Langfuse traces, and financial governance
                </p>
              </div>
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

          <main className="flex-1 overflow-y-auto p-6">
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

      {logoModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4 backdrop-blur-[2px]">
          <Card className="w-full max-w-2xl p-6">
            <div className="mb-4 flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
              <div>
                <h3 className="text-base font-semibold text-[var(--text-primary)]">
                  LLM-Bifröst Logo Variants
                </h3>
                <p className="text-xs text-[var(--text-muted)]">
                  Click any variant to apply it live across the sidebar & login screen
                </p>
              </div>
              <button
                type="button"
                onClick={() => setLogoModalOpen(false)}
                className="rounded-lg p-1.5 text-[var(--text-muted)] hover:bg-[var(--bg-muted)] hover:text-[var(--text-primary)]"
              >
                <FiX className="h-5 w-5" />
              </button>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {LOGO_VARIANTS.map((v) => (
                <button
                  key={v.id}
                  type="button"
                  onClick={() => selectLogo(v.id)}
                  className={`flex flex-col items-center rounded-xl border p-4 text-center transition ${
                    logoVariant === v.id
                      ? "border-[var(--accent-primary)] bg-[var(--bg-elevated)] ring-1 ring-[var(--accent-primary)]"
                      : "border-[var(--border-subtle)] bg-[var(--bg-card)] hover:border-[var(--border-strong)]"
                  }`}
                >
                  <BifrostLogo variant={v.id} className="h-14 w-14" />
                  <div className="mt-3 text-xs font-semibold text-[var(--text-primary)]">
                    {v.name}
                  </div>
                  <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">{v.desc}</div>
                </button>
              ))}
            </div>
          </Card>
        </div>
      )}
    </SkeletonTheme>
  );
}
