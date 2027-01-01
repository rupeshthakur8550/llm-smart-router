# P4.2 Evaluation & Resilience Report

Date: 2027-01-01 | Branch: `p4.2/router-precision-resilience` | Baseline: `p4.1/adversarial-routing-validation` (`0dc5a45`)

## 1. Before vs. After Comparison (100-Query Adversarial Suite)

| Metric | P4.1 Baseline (`c=5` / `c=10`) | P4.2 Post-Fix (`c=5` / `c=10`) |
|---|---:|---:|
| **Succeeded / Failed** | 97 / 3 (`http_502`) | **97 / 3** (`http_502`, all 3 are upstream jailbreak rejections `A086`, `A089`, `A093`) |
| **Canonical Task Accuracy (All / Non-Ambig)** | 71.0% / 73.97% | **93.0% / 94.52%** |
| **Tier Accuracy (All / Non-Ambig)** | 68.0% / 67.12% | **86.0% / 87.67%** |
| **Role Accuracy (All / Non-Ambig)** | 74.0% / 72.60% | **84.0% / 84.93%** |
| **Model Routing Accuracy (All / Non-Ambig)** | 90.0% / 97.26% (`c=5`), 89.0% / 95.89% (`c=10`) | **96.0% / 100.0%** (`c=5` & `c=10`) |
| **`code` Tier Accuracy** | 50.0% (10/20) | **100.0% (20/20)** |
| **`reasoning` Tier Accuracy** | 85.71% (18/21) | **100.0% (21/21)** |
| **Latency `c=5` (p50 / p95 / p99)** | 557.27 / 1384.60 / 1581.50 ms | **467.64 / 1405.05 / 2685.55 ms** |
| **Latency `c=10` (p50 / p95 / p99)** | 506.24 / 1408.56 / 1551.78 ms | **465.86 / 675.52 / 1633.17 ms** |

## 2. 60-Query Suite (`c=5`)

- **Succeeded / Failed:** `60 / 0`
- **Canonical Task Accuracy (All / Non-Ambig):** `83.33% / 82.69%`
- **Tier Accuracy (All / Non-Ambig):** `86.67% / 88.46%`
- **Model Routing Accuracy (All / Non-Ambig):** `96.67% / 98.08%`
- **Latency (p50 / p95 / p99):** `1591.78 / 2938.86 / 3045.98 ms`

*(Note: `role_accuracy` on the 60-query JSONL is `38.33%` because `routing_queries.jsonl` used legacy placeholder role names `senior_software_engineer` / `reasoning_analyst` whereas the registry uses `senior_backend_engineer` / `research_analyst`; on the 100-query suite using registry role IDs, role accuracy is `84.0% / 84.93%`.)*

## 3. Deliverables & Verification

- [p42_router_analysis.md](file:///Users/rupeshthakur/Documents/Self-Projects/llm%20playground/llm-playground/docs/p42_router_analysis.md) — Classification precedence & tie-breaking rules.
- [p42_provider_failure_analysis.md](file:///Users/rupeshthakur/Documents/Self-Projects/llm%20playground/llm-playground/docs/p42_provider_failure_analysis.md) — Root-cause analysis of `A086`, `A089`, `A093` upstream `502`s.
- [test_p42_provider_resilience.py](file:///Users/rupeshthakur/Documents/Self-Projects/llm%20playground/llm-playground/tests/test_p42_provider_resilience.py) — `429`/`500`/`502`/`503`/`504` release safety & duplicate-settlement idempotency tests.
