import { useState } from "react";
import { FiKey, FiRefreshCw, FiSearch, FiShieldOff } from "react-icons/fi";
import { apiFetch, type AuthConfig } from "../api";
import type { CallerRecord } from "../types";
import { Badge, Card, CopyButton } from "./ui";

export function CallersView({
  callers,
  auth,
  onRefresh
}: {
  callers: CallerRecord[];
  auth: AuthConfig | null;
  onRefresh: () => void;
}) {
  const [search, setSearch] = useState("");
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);

  const filtered = callers.filter((c) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return `${c.tenant_id} ${c.project_id} ${c.user_id} ${c.key_name} ${c.key_prefix} ${c.top_model ?? ""}`
      .toLowerCase()
      .includes(q);
  });

  async function handleAction(keyId: string, action: "rotate" | "revoke" | "reset-usage") {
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
            placeholder="Filter by tenant, project, user_id, key name, or model..."
            className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] py-2 pl-9 pr-3 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
          />
        </div>
        <Badge variant="neutral">{filtered.length} callers</Badge>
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
                <th className="px-4 py-3 font-medium">Caller / Virtual Key</th>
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
                return (
                  <tr
                    key={`${c.virtual_key_id}-${c.user_id}`}
                    className="transition-colors hover:bg-[var(--bg-elevated)]"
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
                          onClick={() => handleAction(c.virtual_key_id, "rotate")}
                          title="Rotate Key"
                          className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-1.5 text-[var(--text-secondary)] transition hover:border-[var(--border-strong)] hover:text-[var(--text-primary)] disabled:opacity-40"
                        >
                          <FiKey className="h-3.5 w-3.5" />
                        </button>
                        <button
                          disabled={busyKey === c.virtual_key_id}
                          onClick={() => handleAction(c.virtual_key_id, "reset-usage")}
                          title="Reset Usage"
                          className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-1.5 text-[var(--text-secondary)] transition hover:border-[var(--border-strong)] hover:text-[var(--text-primary)] disabled:opacity-40"
                        >
                          <FiRefreshCw className="h-3.5 w-3.5" />
                        </button>
                        <button
                          disabled={busyKey === c.virtual_key_id || !c.is_active}
                          onClick={() => handleAction(c.virtual_key_id, "revoke")}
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
    </div>
  );
}
