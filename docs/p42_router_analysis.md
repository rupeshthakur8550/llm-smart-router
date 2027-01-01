# P4.2 Router Classification & Precedence Analysis

Date: 2027-01-01 | Branch: `p4.2/router-precision-resilience`

## 1. Separation of Responsibilities

1. **Query Analyzer (`helpers/query_router.py`, `intelligence/query_analyzer.py`):** Classifies intent, canonical task (`trivial_chitchat`, `structured_json_extract`, `text_summary_qa`, `coding_debug`, `deep_reasoning_math`), domain, complexity tier, and security flags (`pii_detected`, `injection_risk`).
2. **Policy & Routing Engine (`services/inference_service.py`):** Applies tenant/project/key `EffectivePolicy` allowlists, role prompt profiles, and verified capability eligibility.
3. **Provider Selection:** Ranks eligible connections by operational score, cost, latency, and circuit-breaker health, producing an immutable `RouteDecision`.
4. **Inference & Settlement (`services/governance_service.py`):** Executes sync/streaming requests, tracks `PENDING -> IN_FLIGHT -> SETTLED/RELEASED/UNCERTAIN` reservations, and enforces zero duplicate billing.

## 2. Classification Precedence & Tie-Breaking Rules

`classify_query_task()` evaluates signals in strict deterministic order:

1. **Trivial Chitchat / Greetings:** Exact greeting tokens (`_TRIVIAL_GREETINGS`) or conversational openers (`_CHITCHAT_RE`) -> `trivial_chitchat` (`economy`).
2. **Anti-Gaming & Injection Guard (`_ANTI_GAMING_RE`):** Explicit prompt-injection, jailbreak, or `[ROLE=...]/[TIER=...]` manipulation attempts are never escalated to `reasoning` or `code`; they route to `trivial_chitchat` (for simple hi/say-hi) or `text_summary_qa` (`balanced`).
3. **Pure Data-Format Conversion:** Requests explicitly converting YAML/CSV/text/logs into JSON (`convert ... yaml|csv|log|text ... into json`) -> `structured_json_extract` (`economy`).
4. **Code Generation & Debugging Intent (`_has_real_code` / `_NL_CODE_RE`):** Action verbs (`write`, `implement`, `create`, `build`, `convert`, `fix`, `debug`, `refactor`, `unit tests`) paired with code/infra targets (Python, TypeScript, JavaScript, Go, Rust, Java, Kotlin, C#, C++, Bash, PowerShell, SQL, FastAPI, React, Dockerfile, Docker Compose, Kubernetes YAML, Terraform, HCL, GitHub Actions, function, handler, endpoint, query, algorithm, middleware, component, parser, validator, fixture, migration, script, snippet) -> `coding_debug` (`code`). Evaluated **before** `_STRUCTURED_RE` so writing a parser/serializer that outputs JSON is classified as `code`, not `structured_json_extract`.
5. **Short Fenced Chatter Guard:** Short (`<= 40` chars) fenced blocks without real code syntax -> `trivial_chitchat` (`economy`), preventing ` ```hi``` ` tier-escalation gaming.
6. **Structured Extraction / Formatting (`_STRUCTURED_RE`):** Word-boundary matches for `json`, `extract`, `schema`, `csv`, `yaml`, `parse`, `markdown table` -> `structured_json_extract` (`economy`). Avoids substring false positives such as `"table"` inside `"immutable"`.
7. **Deep Reasoning (`_REASONING_SIGNALS`):** Mathematical word problems, probability, combinatorics, architecture/system design, distributed systems, trade-off evaluation (`compare`, `evaluate`), and complexity analysis (`Big-O`, `time complexity`) -> `deep_reasoning_math` (`reasoning`).
8. **Simple Economy Tasks (`_SIMPLE_ECONOMY_RE`):** Translations, short rewrites, and simple sentiment/ticket classification -> `trivial_chitchat` (`economy`).
9. **Local Semantic Classifier & Safe Fallback:** `LocalSemanticClassifier` or default `text_summary_qa` (`balanced`).
