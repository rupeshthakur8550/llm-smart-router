export function BillingView({
  billing
}: {
  billing: {
    summary: Array<{ status: string; count: number; reserved_usd: number }>;
    reservations: Array<Record<string, unknown>>;
  };
}) {
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {billing.summary.length === 0 ? (
          <div className="col-span-full rounded-xl border border-slate-800 bg-slate-900/70 p-6 text-center text-sm text-slate-500">
            No active or historical reservations recorded yet.
          </div>
        ) : (
          billing.summary.map((s) => (
            <div key={s.status} className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <div className="text-xs font-medium text-slate-400">{s.status}</div>
              <div className="mt-1 text-2xl font-semibold text-slate-100">{s.count}</div>
              <div className="mt-1 text-xs text-sky-400">${s.reserved_usd.toFixed(6)} reserved</div>
            </div>
          ))
        )}
      </div>

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/70">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 bg-slate-950/60 text-slate-400">
            <tr>
              <th className="px-4 py-3 font-medium">Request ID</th>
              <th className="px-4 py-3 font-medium">Tenant / Project</th>
              <th className="px-4 py-3 font-medium">Caller</th>
              <th className="px-4 py-3 font-medium">Reserved USD</th>
              <th className="px-4 py-3 font-medium">Tokens</th>
              <th className="px-4 py-3 font-medium">Status</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70">
            {billing.reservations.map((r, idx) => (
              <tr key={`${String(r.id ?? idx)}`} className="hover:bg-slate-800/30">
                <td className="px-4 py-3 font-mono text-[11px] text-sky-300">
                  {String(r.request_id ?? r.id ?? "")}
                </td>
                <td className="px-4 py-3 text-slate-300">
                  {String(r.tenant_id ?? "default")} / {String(r.project_id ?? "default")}
                </td>
                <td className="px-4 py-3 text-slate-200">{String(r.user_id ?? "anonymous")}</td>
                <td className="px-4 py-3 text-slate-100">
                  ${Number(r.reserved_usd ?? 0).toFixed(6)}
                </td>
                <td className="px-4 py-3 text-slate-300">{String(r.reserved_tokens ?? 0)}</td>
                <td className="px-4 py-3">
                  <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] text-slate-200">
                    {String(r.status ?? "UNKNOWN")}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function ProvidersView({
  connections,
  models
}: {
  connections: Array<Record<string, unknown>>;
  models: Array<Record<string, unknown>>;
}) {
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
        {connections.map((c) => (
          <div
            key={String(c.id)}
            className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs"
          >
            <div className="flex items-center justify-between">
              <span className="text-sm font-semibold text-slate-100">{String(c.name)}</span>
              <span
                className={`rounded-full px-2 py-0.5 text-[11px] ${
                  c.is_enabled
                    ? "bg-emerald-500/15 text-emerald-300"
                    : "bg-slate-800 text-slate-400"
                }`}
              >
                {c.is_enabled ? "Enabled" : "Disabled"}
              </span>
            </div>
            <div className="mt-1 font-mono text-sky-300">{String(c.provider_code)}</div>
            <div className="mt-2 truncate text-slate-400">{String(c.base_url ?? "default")}</div>
          </div>
        ))}
      </div>

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/70">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 bg-slate-950/60 text-slate-400">
            <tr>
              <th className="px-4 py-3 font-medium">Model ID</th>
              <th className="px-4 py-3 font-medium">Access Status</th>
              <th className="px-4 py-3 font-medium">Enabled</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/70">
            {models.map((m, i) => (
              <tr key={`${String(m.connection_id ?? i)}-${String(m.model_id ?? i)}`}>
                <td className="px-4 py-3 font-mono text-slate-100">{String(m.model_id)}</td>
                <td className="px-4 py-3">
                  <span
                    className={`rounded-full px-2 py-0.5 text-[11px] ${
                      m.access_status === "VERIFIED"
                        ? "bg-emerald-500/15 text-emerald-300"
                        : "bg-amber-500/15 text-amber-300"
                    }`}
                  >
                    {String(m.access_status ?? "UNKNOWN")}
                  </span>
                </td>
                <td className="px-4 py-3 text-slate-300">{m.is_enabled ? "Yes" : "No"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function SecurityAuditView({
  events
}: {
  events: Array<Record<string, unknown>>;
}) {
  return (
    <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/70">
      <table className="w-full text-left text-xs">
        <thead className="border-b border-slate-800 bg-slate-950/60 text-slate-400">
          <tr>
            <th className="px-4 py-3 font-medium">Timestamp</th>
            <th className="px-4 py-3 font-medium">Tenant</th>
            <th className="px-4 py-3 font-medium">Actor</th>
            <th className="px-4 py-3 font-medium">Action</th>
            <th className="px-4 py-3 font-medium">Resource</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-800/70">
          {events.map((ev) => (
            <tr key={String(ev.id)} className="hover:bg-slate-800/30">
              <td className="whitespace-nowrap px-4 py-3 text-slate-400">
                {new Date(String(ev.created_at)).toLocaleString()}
              </td>
              <td className="px-4 py-3 text-slate-300">{String(ev.tenant_id)}</td>
              <td className="px-4 py-3 text-slate-200">{String(ev.actor_id)}</td>
              <td className="px-4 py-3 font-mono text-amber-300">{String(ev.action)}</td>
              <td className="px-4 py-3 text-slate-300">
                {String(ev.resource_type)} · {String(ev.resource_id)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
