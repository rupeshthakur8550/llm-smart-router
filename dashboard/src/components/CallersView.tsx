import { useState } from "react";
import { FiKey, FiRefreshCw, FiSearch, FiShieldOff, FiX } from "react-icons/fi";
import { apiFetch, type AuthConfig } from "../api";
import type { CallerRecord, TraceItem } from "../types";
import { Badge, Card, CopyButton } from "./ui";

export function CallersView({
  callers,
  traces = [],
  auth,
  onRefresh
}: {
  callers: CallerRecord[];
  traces?: TraceItem[];
  auth: AuthConfig | null;
  onRefresh: () => void;
}) {
  const [search, setSearch] = useState("");
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const [selectedCaller, setSelectedCaller] = useState<CallerRecord | null>(null);

  const filtered = callers.filter((c) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return `${c.tenant_id} ${c.project_id} ${c.user_id} ${c.key_name} ${c.key_prefix} ${c.top_model ?? ""}`
      .toLowerCase()
      .includes(q);
  });

  const callerHistory = selectedCaller
    ? traces.filter(
        (t) =>
          t.user_id === selectedCaller.user_id &&
          t.tenant_id === selectedCaller.tenant_id
      )
    : [];

  async function handleAction(
    e: React.MouseEvent,
    keyId: string,
    action: "rotate" | "revoke" | "reset-usage"
  ) {
    e.stopPropagation();
    setBusyKey(keyId);
    setBanner(null);
    try {
      const res = await apiFetch<Record<string, unknown>>(
        `/api/v1/keys/${keyId}/${action}`,
        auth,
        { method: "POST" }
      );
      if (action === "rotate" && typeof res?.api_key === "string") {
        setBanner(`Rotated key ${keyId.slice(0, 8)} — new secret: ${res.api_key}`);
      } else {
        setBanner(`Action '${action}' completed for key ${keyId.slice(0, 8)}.`);
      }
      onRefresh();
    } catch (err) {
      setBanner(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="relative w-full max-w-md">
          <FiSearch className="pointer-events-none absolute left-3.5 top-2.5 h-4 w-4 text-[var(--text-muted)]" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter by tenant, project, user, key name, or model..."
            className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] py-2 pl-9 pr-3 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
          />
        </div>
        <Badge variant="neutral">{filtered.length} users & keys · click any row for history</Badge>
      </div>

      {banner && (
        <div className="rounded-xl border border-sky-500/30 bg-sky-500/10 px-4 py-2.5 text-xs text-sky-700 dark:text-sky-200">
          {banner}
        </div>
      )}

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-muted)]">
              <tr>
                <th className="px-4 py-3 font-medium">User / Virtual Key</th>
                <th className="px-4 py-3 font-medium">Tenant / Project</th>
                <th className="px-4 py-3 font-medium">Requests</th>
                <th className="px-4 py-3 font-medium">Top Model</th>
                <th className="px-4 py-3 font-medium">Tokens</th>
                <th className="px-4 py-3 font-medium">Spend / Budget</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {filtered.map((c) => {
                const budgetPct =
                  c.max_cost_usd && c.max_cost_usd > 0
                    ? Math.min(100, Math.round((c.cost_used_usd / c.max_cost_usd) * 100))
                    : null;
                const isSelected =
                  selectedCaller?.virtual_key_id === c.virtual_key_id &&
                  selectedCaller?.user_id === c.user_id;
                return (
                  <tr
                    key={`${c.virtual_key_id}-${c.user_id}`}
                    onClick={() => setSelectedCaller(c)}
                    className={`cursor-pointer transition-colors hover:bg-[var(--bg-elevated)] ${
                      isSelected ? "bg-[var(--bg-elevated)]" : ""
                    }`}
                  >
                    <td className="px-4 py-3">
                      <div className="font-semibold text-[var(--text-primary)]">{c.user_id}</div>
                      <div className="flex items-center gap-1 text-[11px] text-[var(--text-muted)]">
                        <span>
                          {c.key_name} ({c.key_prefix}…)
                        </span>
                        <CopyButton text={c.virtual_key_id} />
                      </div>
                    </td>
                    <td className="px-4 py-3 text-[var(--text-secondary)]">
                      {c.tenant_id} /{" "}
                      <span className="text-[var(--text-muted)]">{c.project_id}</span>
                    </td>
                    <td className="px-4 py-3">
                      <span className="font-semibold text-[var(--text-primary)]">{c.requests}</span>
                      {c.errors > 0 && (
                        <span className="ml-1.5 text-rose-500">({c.errors} err)</span>
                      )}
                    </td>
                    <td className="px-4 py-3 font-mono text-[var(--accent-primary)]">
                      {c.top_model ?? "—"}
                    </td>
                    <td className="px-4 py-3 font-mono text-[var(--text-secondary)]">
                      {c.total_tokens.toLocaleString()}
                    </td>
                    <td className="px-4 py-3">
                      <div className="font-mono text-[var(--text-primary)]">
                        ${c.cost_used_usd.toFixed(4)}
                        {c.max_cost_usd !== null ? ` / $${c.max_cost_usd.toFixed(2)}` : ""}
                      </div>
                      {budgetPct !== null && (
                        <div className="mt-1.5 h-1.5 w-28 overflow-hidden rounded-full bg-[var(--bg-muted)]">
                          <div
                            className={`h-full rounded-full ${
                              budgetPct > 85 ? "bg-rose-500" : "bg-emerald-500"
                            }`}
                            style={{ width: `${budgetPct}%` }}
                          />
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <Badge variant={c.is_active ? "success" : "danger"}>
                        {c.is_active ? "Active" : "Revoked"}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        <button
                          disabled={busyKey === c.virtual_key_id}
                          onClick={(e) => handleAction(e, c.virtual_key_id, "rotate")}
                          title="Rotate Key"
                          className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-1.5 text-[var(--text-secondary)] transition hover:border-[var(--border-strong)] hover:text-[var(--text-primary)] disabled:opacity-40"
                        >
                          <FiKey className="h-3.5 w-3.5" />
                        </button>
                        <button
                          disabled={busyKey === c.virtual_key_id}
                          onClick={(e) => handleAction(e, c.virtual_key_id, "reset-usage")}
                          title="Reset Usage"
                          className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-1.5 text-[var(--text-secondary)] transition hover:border-[var(--border-strong)] hover:text-[var(--text-primary)] disabled:opacity-40"
                        >
                          <FiRefreshCw className="h-3.5 w-3.5" />
                        </button>
                        <button
                          disabled={busyKey === c.virtual_key_id || !c.is_active}
                          onClick={(e) => handleAction(e, c.virtual_key_id, "revoke")}
                          title="Revoke Key"
                          className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-1.5 text-rose-500 transition hover:bg-rose-500/20 disabled:opacity-30"
                        >
                          <FiShieldOff className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Selectable User / Caller History Drawer */}
      {selectedCaller && (
        <div className="animate-backdrop-in fixed inset-0 z-50 flex justify-end bg-black/50 backdrop-blur-[2px]">
          <div className="animate-drawer-in h-full w-full max-w-2xl overflow-y-auto border-l border-[var(--border-subtle)] bg-[var(--bg-card)] p-6 shadow-2xl">
            <div className="flex items-start justify-between border-b border-[var(--border-subtle)] pb-4">
              <div>
                <div className="flex items-center gap-2">
                  <h3 className="text-base font-semibold text-[var(--text-primary)]">
                    {selectedCaller.user_id}
                  </h3>
                  <Badge variant={selectedCaller.is_active ? "success" : "danger"}>
                    {selectedCaller.is_active ? "Active" : "Revoked"}
                  </Badge>
                </div>
                <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                  {selectedCaller.tenant_id} / {selectedCaller.project_id} ·{" "}
                  {selectedCaller.key_name} ({selectedCaller.key_prefix}…)
                </p>
              </div>
              <button
                type="button"
                onClick={() => setSelectedCaller(null)}
                className="rounded-lg p-1.5 text-[var(--text-muted)] hover:bg-[var(--bg-muted)] hover:text-[var(--text-primary)]"
              >
                <FiX className="h-5 w-5" />
              </button>
            </div>

            <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <div className="text-[11px] text-[var(--text-muted)]">Requests</div>
                <div className="mt-1 text-lg font-semibold text-[var(--text-primary)]">
                  {selectedCaller.requests}
                </div>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <div className="text-[11px] text-[var(--text-muted)]">Total Tokens</div>
                <div className="mt-1 font-mono text-lg font-semibold text-[var(--text-primary)]">
                  {selectedCaller.total_tokens.toLocaleString()}
                </div>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <div className="text-[11px] text-[var(--text-muted)]">Settled Spend</div>
                <div className="mt-1 font-mono text-lg font-semibold text-emerald-500">
                  ${selectedCaller.cost_used_usd.toFixed(4)}
                </div>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <div className="text-[11px] text-[var(--text-muted)]">Reserved Hold</div>
                <div className="mt-1 font-mono text-lg font-semibold text-amber-500">
                  ${selectedCaller.reserved_cost_usd.toFixed(4)}
                </div>
              </div>
            </div>

            {Object.keys(selectedCaller.model_breakdown).length > 0 && (
              <div className="mt-5">
                <div className="mb-2 text-xs font-semibold text-[var(--text-primary)]">
                  Model Breakdown
                </div>
                <div className="flex flex-wrap gap-2">
                  {Object.entries(selectedCaller.model_breakdown).map(([m, cnt]) => (
                    <Badge key={m} variant="accent">
                      {m}: {cnt}
                    </Badge>
                  ))}
                </div>
              </div>
            )}

            <div className="mt-6">
              <div className="mb-3 flex items-center justify-between">
                <h4 className="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                  Call History ({callerHistory.length})
                </h4>
              </div>
              <div className="overflow-hidden rounded-xl border border-[var(--border-subtle)]">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-muted)]">
                    <tr>
                      <th className="px-3 py-2.5 font-medium">Time</th>
                      <th className="px-3 py-2.5 font-medium">Model</th>
                      <th className="px-3 py-2.5 font-medium">Task / Role</th>
                      <th className="px-3 py-2.5 font-medium">Tokens</th>
                      <th className="px-3 py-2.5 font-medium">Latency</th>
                      <th className="px-3 py-2.5 font-medium">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-subtle)]">
                    {callerHistory.length === 0 ? (
                      <tr>
                        <td
                          colSpan={6}
                          className="px-3 py-8 text-center text-[var(--text-muted)]"
                        >
                          No recent call history found for this user.
                        </td>
                      </tr>
                    ) : (
                      callerHistory.map((t) => (
                        <tr
                          key={`${t.request_id}-${t.timestamp}`}
                          className="hover:bg-[var(--bg-elevated)]"
                        >
                          <td className="whitespace-nowrap px-3 py-2.5 text-[var(--text-muted)]">
                            {new Date(t.timestamp).toLocaleTimeString()}
                          </td>
                          <td className="px-3 py-2.5 font-mono text-[var(--accent-primary)]">
                            {t.model}
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="text-[var(--text-primary)]">{t.routed_task}</div>
                            <div className="text-[10px] text-[var(--text-muted)]">
                              {t.routed_role}
                            </div>
                          </td>
                          <td className="px-3 py-2.5 font-mono text-[var(--text-secondary)]">
                            {t.total_tokens}
                          </td>
                          <td className="px-3 py-2.5 font-mono text-[var(--text-secondary)]">
                            {t.latency_ms.toFixed(0)} ms
                          </td>
                          <td className="px-3 py-2.5">
                            <Badge variant={t.status === "success" ? "success" : "danger"}>
                              {t.status}
                            </Badge>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
