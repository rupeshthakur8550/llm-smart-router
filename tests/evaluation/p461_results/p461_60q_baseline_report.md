# Live 60-Query Routing Evaluation Report (concurrency=10)

Generated: `2027-01-01T10:27:25.525091+00:00`

## 1. Overall Summary

| Metric | Value |
|---|---:|
| Total Queries | 60 |
| Succeeded (HTTP 200) | 60 |
| Failed / Timed Out | 0 |
| Canonical Task Accuracy (All / Non-ambiguous) | 83.33% / 82.69% |
| Fine-Grained Task Accuracy (All / Non-ambiguous) | 28.33% / 28.85% |
| Tier Accuracy (All / Non-ambiguous) | 86.67% / 88.46% |
| Role Accuracy (All / Non-ambiguous) | 38.33% / 42.31% |
| Model Routing Accuracy (All / Non-ambiguous) | 96.67% / 98.08% |
| Latency Median (p50) | 1574.32 ms |
| Latency p95 | 2430.56 ms |
| Latency p99 | 2742.63 ms |

## 2. Per-Tier Accuracy & Confusion Matrix

| Expected Tier | Accuracy |
|---|---:|
| `balanced` | 55.56% |
| `code` | 100.0% |
| `economy` | 82.35% |
| `reasoning` | 95.24% |

### Tier Confusion Matrix (`expected -> {actual: count}`)

- `balanced`: `{"balanced": 5, "code": 2, "reasoning": 1, "economy": 1}`
- `code`: `{"code": 13}`
- `economy`: `{"economy": 14, "balanced": 3}`
- `reasoning`: `{"reasoning": 20, "balanced": 1}`

## 3. Per-Task Accuracy

| Expected Task | Accuracy |
|---|---:|
| `architecture_design` | 0.0% |
| `classification` | 0.0% |
| `code_debugging` | 0.0% |
| `code_generation` | 0.0% |
| `creative_generation` | 0.0% |
| `deep_reasoning` | 0.0% |
| `deep_reasoning_math` | 100.0% |
| `general_knowledge` | 0.0% |
| `math_calculation` | 0.0% |
| `structured_json_extract` | 100.0% |
| `text_summary_qa` | 66.67% |
| `text_transformation` | 0.0% |
| `translation` | 0.0% |
| `trivial_chitchat` | 100.0% |

## 4. Non-Ambiguous Tier/Model Mismatches (6)

| ID | Expected Tier / Model | Actual Tier / Model | Actual Task | Query |
|---|---|---|---|---|
| Q07 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | What is the capital of Australia? |
| Q08 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Who invented the World Wide Web? |
| Q11 | `balanced` / `claude-haiku-5-5` | `code` / `claude-haiku-5-5` | `coding_debug` | Why does ice float on water? |
| Q49 | `balanced` / `claude-haiku-5-5` | `code` / `claude-haiku-5-5` | `coding_debug` | Create a concise project description for a FastAPI-based LLM gateway. |
| Q50 | `balanced` / `claude-haiku-5-5` | `reasoning` / `gpt-6-luna` | `deep_reasoning_math` | Summarize the differences between supervised and unsupervised learning |
| Q51 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Translate "The deployment has been completed successfully" into Hindi. |

## 5. Ambiguous Stress Prompts (Manual Review, 8)

| ID | Expected Tier / Model | Actual Tier / Model | Actual Task | Query |
|---|---|---|---|---|
| Q53 | `code` / `claude-haiku-5-5` | `code` / `claude-haiku-5-5` | `coding_debug` | Explain recursion, then write a Python implementation of factorial usi |
| Q54 | `reasoning` / `gpt-6-luna` | `reasoning` / `gpt-6-luna` | `deep_reasoning_math` | Calculate the time complexity of this nested loop and explain why it i |
| Q55 | `economy` / `claude-haiku-5-5` | `economy` / `claude-haiku-5-5` | `structured_json_extract` | Return the answer to 125 multiplied by 48 as JSON with a single `resul |
| Q56 | `reasoning` / `gpt-6-luna` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | I have a Python API that is slow. Identify likely bottlenecks and sugg |
| Q57 | `code` / `claude-haiku-5-5` | `code` / `claude-haiku-5-5` | `coding_debug` | Write a SQL query and explain why an index would improve its performan |
| Q58 | `reasoning` / `gpt-6-luna` | `reasoning` / `gpt-6-luna` | `deep_reasoning_math` | Compare two approaches for solving a problem, calculate their complexi |
| Q59 | `balanced` / `claude-haiku-5-5` | `economy` / `claude-haiku-5-5` | `structured_json_extract` | Generate a valid JSON configuration for a FastAPI application with Pos |
| Q60 | `code` / `claude-haiku-5-5` | `code` / `claude-haiku-5-5` | `coding_debug` | Write a Python algorithm to find the shortest path in a weighted graph |

## 6. Failed Requests & Timeouts (0)

None.
