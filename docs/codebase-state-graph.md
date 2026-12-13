# Codebase and app state graph

Snapshot: 2026-12-13. The [interactive Graphify graph](../graphify-out/graph.html), [machine-readable graph](../graphify-out/graph.json), and [Graphify report](../graphify-out/GRAPH_REPORT.md) are generated from the local codebase. Graphify indexed 63 code files and found 919 nodes, 2,431 edges, and 34 communities. Its extraction used the local AST only, with no LLM or provider call. This page adds implementation status; Graphify's code graph alone cannot establish runtime correctness or production readiness.

## Codebase map

```mermaid
flowchart LR
    Client[API clients] --> Main[FastAPI main and middleware]
    Main --> Mgmt[Management routers]
    Main --> Gateway[Chat and embeddings router]
    Mgmt --> Auth[Management principal and role checks]
    Mgmt --> Connection[ConnectionService]
    Mgmt --> Governance[GovernanceService]
    Gateway --> Intent[Intent classifier and prompt policy]
    Gateway --> Inference[InferenceService]
    Gateway --> Governance
    Gateway --> Guards[Rate, concurrency, cache, circuit controls]
    Connection --> Store[ConnectionDAO]
    Governance --> Store
    Inference --> Store
    Inference --> Selection[Capability catalog and model scorer]
    Inference --> Adapters[OpenAI compatible, Anthropic, Gemini adapters]
    Adapters --> Upstream[Provider connections]
    Store --> SQLite[SQLite database]
    Guards --> Redis[Optional Redis state]
```

The Graphify report identifies `SqliteDAO` (64 edges), `GovernanceService` (53), `ConnectionService` (51), and `InferenceService` (38) as central nodes. Those counts describe code relationships, not traffic or performance.

## Current implementation state

```mermaid
flowchart TD
    Prototype[Functional local gateway prototype]
    Prototype --> Working[Implemented and locally tested]
    Prototype --> Partial[Implemented with material gaps]
    Prototype --> Planned[Specified, not complete]

    Working --> W1[Saved connections, model discovery and access probe]
    Working --> W2[Auto route filters enabled VERIFIED chat models]
    Working --> W3[Virtual keys, tenant scope, provider allowlists]
    Working --> W4[Role permission checks and atomic revocation review]
    Working --> W5[Chat, SSE, embeddings and provider adapters]

    Partial --> P1[Model ranking: name heuristics, no measured task profiles]
    Partial --> P2[Streaming: route resolved twice and usage estimated from SSE bytes]
    Partial --> P3[Eligibility: explicit chat and embeddings differ from auto]
    Partial --> P4[Accounting: reservations can be absent; unknown prices estimated]
    Partial --> P5[Security: interim management keys and incomplete provider URL controls]

    Planned --> N1[Managed identity and denied-action audit]
    Planned --> N2[One immutable RouteDecision and verification expiry]
    Planned --> N3[Normalized streaming usage and exact settlement]
    Planned --> N4[Measured quality-cost-latency ranking]
    Planned --> N5[Postgres migrations, deployment and operational gates]
    Planned --> N6[Live web retrieval product]
```

| Area | State | Evidence |
| --- | --- | --- |
| Local correctness | 55 tests passed at the last recorded `make check` before this graph; no fresh live provider test in this snapshot | `.agents/memory.md`, `tests/` |
| Auto selection | Enabled, `VERIFIED` chat models are filtered by tenant and key allowlists; the seven previously verified KodeKloud model IDs still lack measured capability evidence, and current heuristic scores favor Haiku | `services/inference_service.py`, `helpers/query_router.py`, `docs/production-router-spec.md` |
| Streaming | The router resolves a model before reservation, then `stream_chat_completion()` calls `resolve_model()` again. The router counts serialized SSE characters for estimated completion usage | `routers/completions.py`, `services/inference_service.py` |
| Management security | Tenant scoped DAO access and role checks exist. The configured management keys currently issue platform and tenant admin roles; managed identity and denied-action auditing are open | `helpers/auth.py`, `routers/deps.py`, `dao/sqlite_dao.py` |
| Production readiness | A production configuration gate exists; the remaining P0 security and P1–P4 acceptance gates in the specification are not complete | `config.py`, `docs/production-router-spec.md` |

## Next implementation path

```mermaid
flowchart LR
    P0[P0: complete identity, audit, provider safety] --> P1[P1: one route decision and unified eligibility]
    P1 --> P2[P2: mandatory budget and correct stream accounting]
    P2 --> P3[P3: measured task ranking and safe fallback]
    P3 --> P4[P4: migrations, deployment and operations]
```

The acceptance criteria and detailed gaps are in [Production Router Specification](production-router-spec.md). A web-search request currently receives intent classification only; the app has no retrieval tool.

## Refresh

From the project root, run `graphify update .` after code changes. To rebuild from scratch without provider calls, run `graphify extract . --code-only --max-workers 2`, then `graphify cluster-only . --no-label`. Review this state page against the code and test results when updating it; Graphify does not infer feature completion.
