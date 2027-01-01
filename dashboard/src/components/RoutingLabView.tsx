import { useState } from "react";
import { Play, Sparkles } from "lucide-react";
import { apiFetch, type AuthConfig } from "../api";
import type { SimulateRoutingResponse } from "../types";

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
      <form
        onSubmit={runSimulation}
        className="rounded-xl border border-slate-800 bg-slate-900/70 p-5 space-y-4"
      >
        <div className="flex items-center justify-between">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Sparkles className="h-4 w-4 text-sky-400" />
              Dry-Run Query Analyzer & Route Simulator
            </h3>
            <p className="mt-0.5 text-xs text-slate-400">
              Test how Bifröst classifies task, role, tier, and verified candidates without
              calling an upstream LLM.
            </p>
          </div>
          <button
            type="submit"
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            {loading ? "Analyzing..." : "Simulate Route"}
          </button>
        </div>

        <textarea
          rows={4}
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          className="w-full rounded-lg border border-slate-800 bg-slate-950 p-3 text-sm text-slate-100 focus:border-sky-500 focus:outline-none"
          placeholder="Enter any prompt to inspect classification & candidate model ranking..."
        />
        {error && <div className="text-xs text-rose-400">{error}</div>}
      </form>

      {result && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <h4 className="mb-3 text-sm font-semibold text-slate-200">Classified Intent</h4>
            <dl className="grid grid-cols-2 gap-3 text-xs">
              <div className="rounded-lg bg-slate-950/70 p-3">
                <dt className="text-slate-400">Canonical Task</dt>
                <dd className="mt-1 font-mono text-sky-300">{result.intent.task}</dd>
              </div>
              <div className="rounded-lg bg-slate-950/70 p-3">
                <dt className="text-slate-400">Tier</dt>
                <dd className="mt-1 font-mono text-emerald-300">{result.intent.tier}</dd>
              </div>
              <div className="rounded-lg bg-slate-950/70 p-3">
                <dt className="text-slate-400">Trusted Role</dt>
                <dd className="mt-1 font-mono text-purple-300">{result.intent.role}</dd>
              </div>
              <div className="rounded-lg bg-slate-950/70 p-3">
                <dt className="text-slate-400">Confidence / Max Tokens</dt>
                <dd className="mt-1 text-slate-100">
                  {result.intent.role_confidence} · {result.intent.suggested_max_tokens} tok
                </dd>
              </div>
            </dl>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <h4 className="mb-3 text-sm font-semibold text-slate-200">
              Eligible Verified Candidates ({result.candidates.length})
            </h4>
            <div className="space-y-2 text-xs">
              {result.candidates.length === 0 ? (
                <div className="text-slate-500">No enabled connections/models found.</div>
              ) : (
                result.candidates.map((c) => (
                  <div
                    key={`${c.connection_name}-${c.model_id}`}
                    className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2"
                  >
                    <div>
                      <span className="font-mono font-medium text-slate-100">{c.model_id}</span>
                      <span className="ml-2 text-slate-400">
                        ({c.provider_code} · {c.connection_name})
                      </span>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                        {c.tier}
                      </span>
                      {c.matches_tier && (
                        <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] text-emerald-300">
                          TIER MATCH
                        </span>
                      )}
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] ${
                          c.verified
                            ? "bg-sky-500/20 text-sky-300"
                            : "bg-amber-500/20 text-amber-300"
                        }`}
                      >
                        {c.verified ? "VERIFIED" : "UNVERIFIED"}
                      </span>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
