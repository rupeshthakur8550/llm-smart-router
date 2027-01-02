import { useState } from "react";
import { FiPlay } from "react-icons/fi";
import { TbSparkles } from "react-icons/tb";
import { apiFetch, type AuthConfig } from "../api";
import type { SimulateRoutingResponse } from "../types";
import { Badge, Card } from "./ui";

export function RoutingLabView({ auth }: { auth: AuthConfig | null }) {
  const [prompt, setPrompt] = useState(
    "Design a multi-region PostgreSQL failover architecture with Redis leases."
  );
  const [result, setResult] = useState<SimulateRoutingResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function runSimulation(e: React.FormEvent) {
    e.preventDefault();
    if (!prompt.trim()) return;
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<SimulateRoutingResponse>(
        "/api/v1/admin/routing/simulate",
        auth,
        {
          method: "POST",
          body: JSON.stringify({ prompt })
        }
      );
      setResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Simulation failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="space-y-6">
      <Card className="p-5">
        <form onSubmit={runSimulation} className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
                <TbSparkles className="h-4 w-4 text-[var(--accent-primary)]" />
                Dry-Run Query Analyzer & Route Simulator
              </h3>
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                Inspect task, domain, trusted role, tier, and verified candidates without calling
                an upstream LLM.
              </p>
            </div>
            <button
              type="submit"
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-xl bg-sky-600 px-4 py-2 text-xs font-medium text-white shadow-sm transition hover:bg-sky-500 disabled:opacity-50"
            >
              <FiPlay className="h-3.5 w-3.5" />
              {loading ? "Analyzing..." : "Simulate Route"}
            </button>
          </div>

          <textarea
            rows={4}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3.5 text-sm text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
            placeholder="Enter any prompt to inspect classification & candidate model ranking..."
          />
          {error && <div className="text-xs text-rose-500">{error}</div>}
        </form>
      </Card>

      {result && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <Card className="p-5">
            <h4 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">
              Classified Intent
            </h4>
            <dl className="grid grid-cols-2 gap-3 text-xs">
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <dt className="text-[var(--text-muted)]">Canonical Task</dt>
                <dd className="mt-1 font-mono font-semibold text-[var(--accent-primary)]">
                  {result.intent.task}
                </dd>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <dt className="text-[var(--text-muted)]">Tier</dt>
                <dd className="mt-1 font-mono font-semibold text-emerald-600 dark:text-emerald-300">
                  {result.intent.tier}
                </dd>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <dt className="text-[var(--text-muted)]">Trusted Role</dt>
                <dd className="mt-1 font-mono font-semibold text-violet-600 dark:text-violet-300">
                  {result.intent.role}
                </dd>
              </div>
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <dt className="text-[var(--text-muted)]">Confidence / Max Tokens</dt>
                <dd className="mt-1 font-medium text-[var(--text-primary)]">
                  {result.intent.role_confidence} · {result.intent.suggested_max_tokens} tok
                </dd>
              </div>
            </dl>
          </Card>

          <Card className="p-5">
            <h4 className="mb-3 text-sm font-semibold text-[var(--text-primary)]">
              Eligible Verified Candidates ({result.candidates.length})
            </h4>
            <div className="space-y-2 text-xs">
              {result.candidates.length === 0 ? (
                <div className="text-[var(--text-muted)]">
                  No enabled connections/models found.
                </div>
              ) : (
                result.candidates.map((c) => (
                  <div
                    key={`${c.connection_name}-${c.model_id}`}
                    className="flex items-center justify-between rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3.5 py-2.5"
                  >
                    <div>
                      <span className="font-mono font-semibold text-[var(--text-primary)]">
                        {c.model_id}
                      </span>
                      <span className="ml-2 text-[var(--text-muted)]">
                        ({c.provider_code} · {c.connection_name})
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <Badge variant="neutral">{c.tier}</Badge>
                      {c.matches_tier && <Badge variant="success">TIER MATCH</Badge>}
                      <Badge variant={c.verified ? "info" : "warning"}>
                        {c.verified ? "VERIFIED" : "UNVERIFIED"}
                      </Badge>
                    </div>
                  </div>
                ))
              )}
            </div>
          </Card>
        </div>
      )}
    </div>
  );
}
