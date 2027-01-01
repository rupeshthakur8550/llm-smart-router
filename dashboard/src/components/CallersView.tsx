import { useState } from "react";
import { KeyRound, RefreshCw, Search, ShieldOff } from "lucide-react";
import { apiFetch, type AuthConfig } from "../api";
import type { CallerRecord } from "../types";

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
        setBanner(`Action '${action}' succeeded for key ${keyId.slice(0, 8)}.`);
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
          <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter by tenant, project, user_id, key name, or model..."
            className="w-full rounded-lg border border-slate-800 bg-slate-900 py-2 pl-9 pr-3 text-sm text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
          />
        </div>
        <div className="text-xs text-slate-400">{filtered.length} callers</div>
      </div>

      {banner && (
        <div className="rounded-lg border border-sky-800/70 bg-sky-950/40 px-4 py-2.5 text-xs text-sky-200">
          {banner}
        </div>
      )}

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/70">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 bg-slate-950/60 text-slate-400">
            <tr>
              <th className="px-4 py-3 font-medium">Caller / Key</th>
              <th className="px-4 py-3 font-medium">Tenant / Project</th>
              <th className="px-4 py-3 font-medium">Requests</th>
              <th className="px-4 py-3 font-medium">Top Model</th>
              <th className="px-4 py-3 font-medium">Tokens</th>
              <th className="px-4 py-3 font-medium">Spend / Budget</th>
              <th className="px-4 py-3 font-medium">Status</th>
              <th className="px-4 py-3 font-medium text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70">
            {filtered.map((c) => {
              const budgetPct =
                c.max_cost_usd && c.max_cost_usd > 0
                  ? Math.min(100, Math.round((c.cost_used_usd / c.max_cost_usd) * 100))
                  : null;
              return (
                <tr key={`${c.virtual_key_id}-${c.user_id}`} className="hover:bg-slate-800/30">
                  <td className="px-4 py-3">
                    <div className="font-medium text-slate-100">{c.user_id}</div>
                    <div className="text-[11px] text-slate-400">
                      {c.key_name} ({c.key_prefix}…)
                    </div>
                  </td>
                  <td className="px-4 py-3 text-slate-300">
                    {c.tenant_id} / <span className="text-slate-400">{c.project_id}</span>
                  </td>
                  <td className="px-4 py-3">
                    <span className="font-medium text-slate-100">{c.requests}</span>
                    {c.errors > 0 && (
                      <span className="ml-1.5 text-rose-400">({c.errors} err)</span>
                    )}
                  </td>
                  <td className="px-4 py-3 font-mono text-sky-300">{c.top_model ?? "—"}</td>
                  <td className="px-4 py-3 text-slate-300">
                    {c.total_tokens.toLocaleString()}
                  </td>
                  <td className="px-4 py-3">
                    <div className="text-slate-100">
                      ${c.cost_used_usd.toFixed(4)}
                      {c.max_cost_usd !== null ? ` / $${c.max_cost_usd.toFixed(2)}` : ""}
                    </div>
                    {budgetPct !== null && (
                      <div className="mt-1 h-1.5 w-24 overflow-hidden rounded-full bg-slate-800">
                        <div
                          className={`h-full ${
                            budgetPct > 85 ? "bg-rose-500" : "bg-emerald-500"
                          }`}
                          style={{ width: `${budgetPct}%` }}
                        />
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    <span
                      className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-medium ${
                        c.is_active
                          ? "bg-emerald-500/15 text-emerald-300"
                          : "bg-rose-500/15 text-rose-300"
                      }`}
                    >
                      {c.is_active ? "Active" : "Revoked"}
                    </span>
                  </td>
                  <td className="px-4 py-3 text-right">
                    <div className="inline-flex items-center gap-1.5">
                      <button
                        disabled={busyKey === c.virtual_key_id}
                        onClick={() => handleAction(c.virtual_key_id, "rotate")}
                        title="Rotate Key"
                        className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800 disabled:opacity-50"
                      >
                        <KeyRound className="inline h-3 w-3" />
                      </button>
                      <button
                        disabled={busyKey === c.virtual_key_id}
                        onClick={() => handleAction(c.virtual_key_id, "reset-usage")}
                        title="Reset Usage"
                        className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800 disabled:opacity-50"
                      >
                        <RefreshCw className="inline h-3 w-3" />
                      </button>
                      <button
                        disabled={busyKey === c.virtual_key_id || !c.is_active}
                        onClick={() => handleAction(c.virtual_key_id, "revoke")}
                        title="Revoke Key"
                        className="rounded border border-rose-800/70 px-2 py-1 text-[11px] text-rose-300 hover:bg-rose-950/50 disabled:opacity-40"
                      >
                        <ShieldOff className="inline h-3 w-3" />
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
