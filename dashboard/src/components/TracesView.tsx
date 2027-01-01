import { useState } from "react";
import { ExternalLink, Search, X } from "lucide-react";
import { apiFetch, type AuthConfig } from "../api";
import type { TraceDetailResponse, TraceItem } from "../types";

export function TracesView({
  traces,
  langfuseConfigured,
  auth
}: {
  traces: TraceItem[];
  langfuseConfigured: boolean;
  auth: AuthConfig | null;
}) {
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<TraceDetailResponse | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const filtered = traces.filter((t) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return `${t.trace_id} ${t.request_id} ${t.tenant_id} ${t.user_id} ${t.model} ${t.routed_task} ${t.routed_role}`
      .toLowerCase()
      .includes(q);
  });

  async function openTrace(traceId: string) {
    setLoadingDetail(true);
    try {
      const detail = await apiFetch<TraceDetailResponse>(
        `/api/v1/admin/traces/${encodeURIComponent(traceId)}`,
        auth
      );
      setSelected(detail);
    } catch {
      setSelected(null);
    } finally {
      setLoadingDetail(false);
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
            placeholder="Search trace_id, request_id, caller, task, role, or model..."
            className="w-full rounded-lg border border-slate-800 bg-slate-900 py-2 pl-9 pr-3 text-sm text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
          />
        </div>
        <div className="text-xs text-slate-400">
          {filtered.length} traces · Langfuse {langfuseConfigured ? "Connected" : "Optional"}
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/70">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 bg-slate-950/60 text-slate-400">
            <tr>
              <th className="px-4 py-3 font-medium">Time</th>
              <th className="px-4 py-3 font-medium">Trace / Request</th>
              <th className="px-4 py-3 font-medium">Caller</th>
              <th className="px-4 py-3 font-medium">Task & Role</th>
              <th className="px-4 py-3 font-medium">Model</th>
              <th className="px-4 py-3 font-medium">Tokens</th>
              <th className="px-4 py-3 font-medium">Latency</th>
              <th className="px-4 py-3 font-medium">Status</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70">
            {filtered.map((t) => (
              <tr
                key={`${t.request_id}-${t.timestamp}`}
                onClick={() => openTrace(t.trace_id || t.request_id)}
                className="cursor-pointer hover:bg-slate-800/40"
              >
                <td className="whitespace-nowrap px-4 py-3 text-slate-400">
                  {new Date(t.timestamp).toLocaleTimeString()}
                </td>
                <td className="px-4 py-3 font-mono text-[11px] text-sky-300">
                  {(t.trace_id || t.request_id).slice(0, 14)}…
                </td>
                <td className="px-4 py-3 text-slate-200">
                  {t.user_id} <span className="text-slate-500">({t.tenant_id})</span>
                </td>
                <td className="px-4 py-3">
                  <div className="text-slate-100">{t.routed_task}</div>
                  <div className="text-[11px] text-slate-400">{t.routed_role}</div>
                </td>
                <td className="px-4 py-3 font-mono text-emerald-300">
                  {t.model}
                  {t.cache_hit && (
                    <span className="ml-1.5 rounded bg-sky-500/20 px-1.5 py-0.5 text-[10px] text-sky-300">
                      CACHE
                    </span>
                  )}
                </td>
                <td className="px-4 py-3 text-slate-300">{t.total_tokens}</td>
                <td className="px-4 py-3 text-slate-300">{t.latency_ms.toFixed(0)} ms</td>
                <td className="px-4 py-3">
                  <span
                    className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-medium ${
                      t.status === "success"
                        ? "bg-emerald-500/15 text-emerald-300"
                        : "bg-rose-500/15 text-rose-300"
                    }`}
                  >
                    {t.status}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {(selected || loadingDetail) && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/60">
          <div className="h-full w-full max-w-xl overflow-y-auto border-l border-slate-800 bg-slate-950 p-6">
            <div className="flex items-center justify-between border-b border-slate-800 pb-4">
              <div>
                <h3 className="text-base font-semibold text-slate-100">Trace Waterfall</h3>
                <p className="font-mono text-xs text-slate-400">{selected?.trace_id}</p>
              </div>
              <button
                onClick={() => setSelected(null)}
                className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            {loadingDetail ? (
              <div className="py-12 text-center text-sm text-slate-400">
                Loading trace & Langfuse payload...
              </div>
            ) : (
              selected && (
                <div className="mt-5 space-y-5 text-xs">
                  <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                    <div className="mb-2 font-semibold text-slate-200">Execution Stages</div>
                    <div className="space-y-2">
                      {[
                        { stage: "1. Auth & EffectivePolicy", pct: 10 },
                        {
                          stage: `2. Query Analyzer (${selected.telemetry?.routed_task ?? "auto"} / ${selected.telemetry?.routed_role ?? "assistant"})`,
                          pct: 22
                        },
                        {
                          stage: `3. Cache & Budget Reserve (${selected.telemetry?.cache_hit ? "HIT" : "MISS"})`,
                          pct: 35
                        },
                        {
                          stage: `4. Provider Dispatch (${selected.telemetry?.model ?? selected.ledger?.model ?? "unknown"})`,
                          pct: 88
                        },
                        {
                          stage: `5. Ledger Settlement (${selected.ledger?.status ?? selected.telemetry?.status ?? "ok"})`,
                          pct: 100
                        }
                      ].map((s) => (
                        <div key={s.stage}>
                          <div className="mb-1 flex justify-between text-slate-300">
                            <span>{s.stage}</span>
                            <span>{s.pct}%</span>
                          </div>
                          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                            <div
                              className="h-full bg-sky-500"
                              style={{ width: `${s.pct}%` }}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                    <div className="mb-2 flex items-center justify-between">
                      <span className="font-semibold text-slate-200">Langfuse Trace</span>
                      {selected.langfuse.configured && (
                        <a
                          href={selected.langfuse.url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 text-sky-400 hover:underline"
                        >
                          Open in Langfuse <ExternalLink className="h-3 w-3" />
                        </a>
                      )}
                    </div>
                    {!selected.langfuse.configured ? (
                      <p className="text-slate-400">
                        Set <code>LANGFUSE_PUBLIC_KEY</code> and{" "}
                        <code>LANGFUSE_SECRET_KEY</code> to stream Langfuse spans here.
                      </p>
                    ) : selected.langfuse.error ? (
                      <p className="text-amber-400">{selected.langfuse.error}</p>
                    ) : (
                      <pre className="max-h-64 overflow-auto rounded-lg bg-slate-950 p-3 text-[11px] text-slate-300">
                        {JSON.stringify(selected.langfuse.data, null, 2)}
                      </pre>
                    )}
                  </div>

                  {selected.ledger && (
                    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                      <div className="mb-2 font-semibold text-slate-200">Billing Ledger</div>
                      <pre className="overflow-auto rounded-lg bg-slate-950 p-3 text-[11px] text-slate-300">
                        {JSON.stringify(selected.ledger, null, 2)}
                      </pre>
                    </div>
                  )}
                </div>
              )
            )}
          </div>
        </div>
      )}
    </div>
  );
}
