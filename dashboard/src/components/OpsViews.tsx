import * as Tabs from "@radix-ui/react-tabs";
import { Badge, Card, SpotlightCard } from "./ui";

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
          <Card className="col-span-full p-6 text-center text-sm text-[var(--text-muted)]">
            No active or historical reservations recorded yet.
          </Card>
        ) : (
          billing.summary.map((s) => (
            <SpotlightCard key={s.status} className="p-4">
              <div className="text-xs font-medium text-[var(--text-muted)]">{s.status}</div>
              <div className="mt-1.5 text-2xl font-semibold text-[var(--text-primary)]">
                {s.count}
              </div>
              <div className="mt-1 font-mono text-xs text-[var(--accent-primary)]">
                ${s.reserved_usd.toFixed(6)} reserved
              </div>
            </SpotlightCard>
          ))
        )}
      </div>

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-muted)]">
              <tr>
                <th className="px-4 py-3 font-medium">Request ID</th>
                <th className="px-4 py-3 font-medium">Tenant / Project</th>
                <th className="px-4 py-3 font-medium">Caller</th>
                <th className="px-4 py-3 font-medium">Reserved USD</th>
                <th className="px-4 py-3 font-medium">Tokens</th>
                <th className="px-4 py-3 font-medium">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {billing.reservations.map((r, idx) => (
                <tr
                  key={`${String(r.id ?? idx)}`}
                  className="transition-colors hover:bg-[var(--bg-elevated)]"
                >
                  <td className="px-4 py-3 font-mono text-[11px] text-[var(--accent-primary)]">
                    {String(r.request_id ?? r.id ?? "")}
                  </td>
                  <td className="px-4 py-3 text-[var(--text-secondary)]">
                    {String(r.tenant_id ?? "default")} / {String(r.project_id ?? "default")}
                  </td>
                  <td className="px-4 py-3 text-[var(--text-primary)]">
                    {String(r.user_id ?? "anonymous")}
                  </td>
                  <td className="px-4 py-3 font-mono text-[var(--text-primary)]">
                    ${Number(r.reserved_usd ?? 0).toFixed(6)}
                  </td>
                  <td className="px-4 py-3 font-mono text-[var(--text-secondary)]">
                    {String(r.reserved_tokens ?? 0)}
                  </td>
                  <td className="px-4 py-3">
                    <Badge variant={r.status === "SETTLED" ? "success" : "neutral"}>
                      {String(r.status ?? "UNKNOWN")}
                    </Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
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
    <Tabs.Root defaultValue="connections" className="space-y-4">
      <Tabs.List className="inline-flex rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-1 text-xs">
        <Tabs.Trigger
          value="connections"
          className="rounded-lg px-3.5 py-1.5 font-medium text-[var(--text-muted)] transition data-[state=active]:bg-[var(--bg-card)] data-[state=active]:text-[var(--text-primary)] data-[state=active]:shadow-sm"
        >
          Connections ({connections.length})
        </Tabs.Trigger>
        <Tabs.Trigger
          value="models"
          className="rounded-lg px-3.5 py-1.5 font-medium text-[var(--text-muted)] transition data-[state=active]:bg-[var(--bg-card)] data-[state=active]:text-[var(--text-primary)] data-[state=active]:shadow-sm"
        >
          Model Catalog ({models.length})
        </Tabs.Trigger>
      </Tabs.List>

      <Tabs.Content value="connections">
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {connections.map((c) => (
            <SpotlightCard key={String(c.id)} className="p-4 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-sm font-semibold text-[var(--text-primary)]">
                  {String(c.connection_name ?? c.name ?? "Connection")}
                </span>
                <Badge variant={c.connection_status === "connected" || c.is_enabled ? "success" : "neutral"}>
                  {c.connection_status === "connected" || c.is_enabled ? "Connected" : "Disabled"}
                </Badge>
              </div>
              <div className="mt-1 font-mono text-[var(--accent-primary)]">
                {String(c.provider_code)}
              </div>
              <div className="mt-2 truncate text-[var(--text-muted)]">
                {String(c.base_url ?? "default")}
              </div>
            </SpotlightCard>
          ))}
        </div>
      </Tabs.Content>

      <Tabs.Content value="models">
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-muted)]">
                <tr>
                  <th className="px-4 py-3 font-medium">Model ID</th>
                  <th className="px-4 py-3 font-medium">Access Status</th>
                  <th className="px-4 py-3 font-medium">Enabled</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {models.map((m, i) => (
                  <tr
                    key={`${String(m.connection_id ?? i)}-${String(m.model_id ?? i)}`}
                    className="transition-colors hover:bg-[var(--bg-elevated)]"
                  >
                    <td className="px-4 py-3 font-mono font-medium text-[var(--text-primary)]">
                      {String(m.model_id)}
                    </td>
                    <td className="px-4 py-3">
                      <Badge variant={m.access_status === "VERIFIED" ? "success" : "warning"}>
                        {String(m.access_status ?? "UNKNOWN")}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-[var(--text-secondary)]">
                      {m.is_enabled ? "Yes" : "No"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      </Tabs.Content>
    </Tabs.Root>
  );
}

export function SecurityAuditView({
  events
}: {
  events: Array<Record<string, unknown>>;
}) {
  return (
    <Card className="overflow-hidden">
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-muted)]">
            <tr>
              <th className="px-4 py-3 font-medium">Timestamp</th>
              <th className="px-4 py-3 font-medium">Tenant</th>
              <th className="px-4 py-3 font-medium">Actor</th>
              <th className="px-4 py-3 font-medium">Action</th>
              <th className="px-4 py-3 font-medium">Resource</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--border-subtle)]">
            {events.map((ev) => (
              <tr
                key={String(ev.id)}
                className="transition-colors hover:bg-[var(--bg-elevated)]"
              >
                <td className="whitespace-nowrap px-4 py-3 text-[var(--text-muted)]">
                  {new Date(String(ev.created_at)).toLocaleString()}
                </td>
                <td className="px-4 py-3 text-[var(--text-secondary)]">
                  {String(ev.tenant_id)}
                </td>
                <td className="px-4 py-3 text-[var(--text-primary)]">{String(ev.actor_id)}</td>
                <td className="px-4 py-3 font-mono text-amber-600 dark:text-amber-300">
                  {String(ev.action)}
                </td>
                <td className="px-4 py-3 text-[var(--text-secondary)]">
                  {String(ev.resource_type)} · {String(ev.resource_id)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
