# Codebase and app state graph

Snapshot: 2026-12-15. The [interactive Graphify graph](../graphify-out/graph.html), [machine-readable graph](../graphify-out/graph.json), and [Graphify report](../graphify-out/GRAPH_REPORT.md) were refreshed locally. Graphify reports 105 scanned files, 1,762 nodes, 4,696 edges, and 112 communities. The update used local AST extraction without an LLM or provider call. A code graph does not prove runtime correctness.

## Codebase map

```mermaid
flowchart LR
    Client[API clients] --> Main[FastAPI and middleware]
    Main --> Mgmt[Management routers]
    Main --> Gateway[Chat and embeddings router]
    Mgmt --> Auth[Management identity and policy checks]
    Mgmt --> Connection[ConnectionService]
    Mgmt --> Governance[GovernanceService]
    Gateway --> Intelligence[Task, rewrite, ranking, prompt policy]
    Gateway --> Inference[InferenceService and RouteDecision]
    Gateway --> Governance
    Gateway --> Coordination[Quotas, leases, cache, circuit, fairness]
    Connection --> DAO[ConnectionDAO]
    Governance --> DAO
    Inference --> DAO
    Inference --> Registry[Bounded provider client registry]
    Registry --> Adapters[OpenAI compatible, Anthropic, Gemini]
    Adapters --> Upstream[Provider connections]
    DAO --> Postgres[PostgreSQL and Alembic]
    DAO --> SQLite[SQLite development store]
    Coordination --> Redis[Redis distributed state]
```

Graphify identifies `ConnectionService`, `ConnectionDAO`, `InferenceService`, and the management permission checks among the central code nodes. Edge counts describe source relationships, not request volume or performance.

## Implementation state

```mermaid
flowchart TD
    App[Existing modular gateway]
    App --> Frozen[P0-P3 feature scopes reported frozen]
    App --> P4[P4 production acceptance in progress]
    App --> Future[P5-P6 deferred]
    Frozen --> Security[Virtual keys, policy, reservations, tenant scope]
    Frozen --> Routing[Immutable route decision, verification, task ranking]
    Frozen --> Distributed[PostgreSQL DAO, Redis coordination, migrations]
    P4 --> Local[Local tests and selected transport fixes verified]
    P4 --> Live[Live PostgreSQL, Redis, Docker, restore, sustained load pending]
    P4 --> Correctness[Streaming uncertainty and late reconciliation still open]
    Future --> Adaptive[Adaptive learning and premium inference]
```

| Area | Current evidence | Limit |
| --- | --- | --- |
| Regression suite | Latest local `make check` result is in [P4 acceptance report](P4-acceptance-report.md) | Infrastructure tests skip when PostgreSQL/Redis are unavailable. |
| Transport | Production pinned transport has pre-parser body and SSE event bounds; unsupported compression is rejected | Actual SDK socket behavior and slow-client deadlines need live validation. |
| Financial ledger | SQLite late settlement and idempotency regression is local; PostgreSQL CTE is corrected in code | PostgreSQL concurrency and rollback tests are blocked without a live server. |
| Provider clients | Registry has bounded capacity, version retirement, and in-flight leases | Real connection reuse and pool utilization are unmeasured. |
| Deployment | Production configuration requires PostgreSQL and Redis; Compose parses | Docker build and rollout were blocked by socket permissions in this session. |
| Model quality | Versioned evaluation and benchmark modules exist | Downstream quality and cost savings across real provider models are not established here. |

## Next gate

```mermaid
flowchart LR
    Local[Local correctness and static review] --> Infra[Live PostgreSQL and Redis tests]
    Infra --> Load[Mixed sustained load and fault drills]
    Load --> Recovery[Restore and rollback drill]
    Recovery --> Accept[P4 acceptance review]
    Accept --> Future[P5-P6 roadmap]
```

See [P4 acceptance report](P4-acceptance-report.md) for the exact evidence and unresolved items. Web retrieval remains outside the current gateway implementation.

## Refresh

Run `graphify update . --force` after code changes, then review the status labels against tests and live evidence. Graphify does not infer feature completion or production readiness.
