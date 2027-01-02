import { useState } from "react";
import { FiExternalLink, FiSearch, FiX } from "react-icons/fi";
import { apiFetch, type AuthConfig } from "../api";
import type { TraceDetailResponse, TraceItem } from "../types";
import { Badge, Card, CopyButton } from "./ui";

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
          <FiSearch className="pointer-events-none absolute left-3.5 top-2.5 h-4 w-4 text-[var(--text-muted)]" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search trace_id, request_id, caller, task, role, or model..."
            className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] py-2 pl-9 pr-3 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
          />
        </div>
        <div className="flex items-center gap-2">
          <Badge variant="neutral">{filtered.length} traces</Badge>
          <Badge variant={langfuseConfigured ? "success" : "warning"}>
            Langfuse {langfuseConfigured ? "Connected" : "Optional"}
          </Badge>
        </div>
      </div>

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-muted)]">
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
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {filtered.map((t) => (
                <tr
                  key={`${t.request_id}-${t.timestamp}`}
                  onClick={() => openTrace(t.trace_id || t.request_id)}
                  className="cursor-pointer transition-colors hover:bg-[var(--bg-elevated)]"
                >
                  <td className="whitespace-nowrap px-4 py-3 text-[var(--text-muted)]">
                    {new Date(t.timestamp).toLocaleTimeString()}
                  </td>
                  <td className="px-4 py-3 font-mono text-[11px] text-[var(--accent-primary)]">
                    <span className="inline-flex items-center gap-1">
                      {(t.trace_id || t.request_id).slice(0, 14)}…
                      <CopyButton text={t.trace_id || t.request_id} />
                    </span>
                  </td>
                  <td className="px-4 py-3 text-[var(--text-primary)]">
                    {t.user_id}{" "}
                    <span className="text-[var(--text-muted)]">({t.tenant_id})</span>
                  </td>
                  <td className="px-4 py-3">
                    <div className="font-medium text-[var(--text-primary)]">{t.routed_task}</div>
                    <div className="text-[11px] text-[var(--text-muted)]">{t.routed_role}</div>
                  </td>
                  <td className="px-4 py-3 font-mono text-emerald-600 dark:text-emerald-300">
                    {t.model}
                    {t.cache_hit && (
                      <Badge variant="info" className="ml-2">
                        CACHE
                      </Badge>
                    )}
                  </td>
                  <td className="px-4 py-3 font-mono text-[var(--text-secondary)]">
                    {t.total_tokens}
                  </td>
                  <td className="px-4 py-3 font-mono text-[var(--text-secondary)]">
                    {t.latency_ms.toFixed(0)} ms
                  </td>
                  <td className="px-4 py-3">
                    <Badge variant={t.status === "success" ? "success" : "danger"}>
                      {t.status}
                    </Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      {(selected || loadingDetail) && (
        <div className="animate-backdrop-in fixed inset-0 z-50 flex justify-end bg-black/50 backdrop-blur-[2px]">
          <div className="animate-drawer-in h-full w-full max-w-xl overflow-y-auto border-l border-[var(--border-subtle)] bg-[var(--bg-card)] p-6 shadow-2xl">
            <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-4">
              <div>
                <h3 className="text-base font-semibold text-[var(--text-primary)]">
                  Trace Waterfall & Langfuse Inspector
                </h3>
                <p className="font-mono text-xs text-[var(--text-muted)]">{selected?.trace_id}</p>
              </div>
              <button
                onClick={() => setSelected(null)}
                className="rounded-lg p-1.5 text-[var(--text-muted)] hover:bg-[var(--bg-muted)] hover:text-[var(--text-primary)]"
              >
                <FiX className="h-5 w-5" />
              </button>
            </div>

            {loadingDetail ? (
              <div className="py-12 text-center text-sm text-[var(--text-muted)]">
                Loading trace & Langfuse payload...
              </div>
            ) : (
              selected && (
                <div className="mt-5 space-y-5 text-xs">
                  <Card className="bg-[var(--bg-elevated)] p-4">
                    <div className="mb-3 font-semibold text-[var(--text-primary)]">
                      Execution Stages
                    </div>
                    <div className="space-y-2.5">
                      {[
                        { stage: "1. Auth & EffectivePolicy", pct: 10 },
                        {
                          stage: `2. Query Analyzer (${selected.telemetry?.routed_task ?? "auto"} / ${selected.telemetry?.routed_role ?? "assistant"})`,
                          pct: 24
                        },
                        {
                          stage: `3. Cache & Budget Reserve (${selected.telemetry?.cache_hit ? "HIT" : "MISS"})`,
                          pct: 38
                        },
                        {
                          stage: `4. Provider Dispatch (${selected.telemetry?.model ?? selected.ledger?.model ?? "unknown"})`,
                          pct: 86
                        },
                        {
                          stage: `5. Ledger Settlement (${selected.ledger?.status ?? selected.telemetry?.status ?? "ok"})`,
                          pct: 100
                        }
                      ].map((s) => (
                        <div key={s.stage}>
                          <div className="mb-1 flex justify-between text-[var(--text-secondary)]">
                            <span>{s.stage}</span>
                            <span className="font-mono">{s.pct}%</span>
                          </div>
                          <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-muted)]">
                            <div
                              className="h-full rounded-full bg-[var(--accent-primary)]"
                              style={{ width: `${s.pct}%` }}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                  </Card>

                  <Card className="bg-[var(--bg-elevated)] p-4">
                    <div className="mb-2 flex items-center justify-between">
                      <span className="font-semibold text-[var(--text-primary)]">
                        Langfuse Trace
                      </span>
                      {selected.langfuse.configured && (
                        <a
                          href={selected.langfuse.url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 font-medium text-[var(--accent-primary)] hover:underline"
                        >
                          Open in Langfuse <FiExternalLink className="h-3 w-3" />
                        </a>
                      )}
                    </div>
                    {!selected.langfuse.configured ? (
                      <p className="text-[var(--text-muted)]">
                        Set <code>LANGFUSE_PUBLIC_KEY</code> and{" "}
                        <code>LANGFUSE_SECRET_KEY</code> to stream Langfuse spans here.
                      </p>
                    ) : selected.langfuse.error ? (
                      <p className="text-amber-500">{selected.langfuse.error}</p>
                    ) : (
                      <pre className="max-h-64 overflow-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3 text-[11px] text-[var(--text-secondary)]">
                        {JSON.stringify(selected.langfuse.data, null, 2)}
                      </pre>
                    )}
                  </Card>

                  {selected.ledger && (
                    <Card className="bg-[var(--bg-elevated)] p-4">
                      <div className="mb-2 font-semibold text-[var(--text-primary)]">
                        Billing Ledger
                      </div>
                      <pre className="overflow-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3 text-[11px] text-[var(--text-secondary)]">
                        {JSON.stringify(selected.ledger, null, 2)}
                      </pre>
                    </Card>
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
