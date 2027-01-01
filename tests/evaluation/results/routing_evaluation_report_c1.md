# Live 60-Query Routing Evaluation Report (concurrency=1)

Generated: `2027-01-01T08:59:58.495959+00:00`

## 1. Overall Summary

| Metric | Value |
|---|---:|
| Total Queries | 60 |
| Succeeded (HTTP 200) | 45 |
| Failed / Timed Out | 15 |
| Task Accuracy (All / Non-ambiguous) | 21.67% / 21.15% |
| Tier Accuracy (All / Non-ambiguous) | 35.0% / 36.54% |
| Model Routing Accuracy (All / Non-ambiguous) | 58.33% / 59.62% |
| Latency Median (p50) | 1384.77 ms |
| Latency p95 | 2795.82 ms |
| Latency p99 | 3016.57 ms |

## 2. Per-Tier Accuracy & Confusion Matrix

| Expected Tier | Accuracy |
|---|---:|
| `balanced` | 66.67% |
| `code` | 30.77% |
| `economy` | 41.18% |
| `reasoning` | 19.05% |

### Tier Confusion Matrix (`expected -> {actual: count}`)

- `balanced`: `{"balanced": 6, "code": 1, "reasoning": 1, "economy": 1}`
- `code`: `{"balanced": 6, "code": 4, "reasoning": 3}`
- `economy`: `{"economy": 7, "balanced": 10}`
- `reasoning`: `{"balanced": 14, "economy": 2, "reasoning": 4, "code": 1}`

## 3. Per-Task Accuracy

| Expected Task | Accuracy |
|---|---:|
| `architecture_design` | 0.0% |
| `classification` | 0.0% |
| `code_debugging` | 0.0% |
| `code_generation` | 0.0% |
| `creative_generation` | 0.0% |
| `deep_reasoning` | 0.0% |
| `deep_reasoning_math` | 0.0% |
| `general_knowledge` | 0.0% |
| `math_calculation` | 0.0% |
| `structured_json_extract` | 100.0% |
| `text_summary_qa` | 83.33% |
| `text_transformation` | 0.0% |
| `translation` | 0.0% |
| `trivial_chitchat` | 66.67% |

## 4. Non-Ambiguous Tier/Model Mismatches (36)

| ID | Expected Tier / Model | Actual Tier / Model | Actual Task | Query |
|---|---|---|---|---|
| Q03 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | What can you help me with? |
| Q04 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Tell me a fun fact about space. |
| Q05 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Give me three creative names for a coffee shop. |
| Q06 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Explain what an API is in one simple sentence. |
| Q07 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | What is the capital of Australia? |
| Q08 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Who invented the World Wide Web? |
| Q11 | `balanced` / `claude-haiku-5-5` | `code` / `claude-haiku-5-5` | `coding_debug` | Why does ice float on water? |
| Q13 | `code` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Write a Python function that checks whether a string is a palindrome.  |
| Q14 | `code` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Implement binary search in Python with type hints and explain its comp |
| Q15 | `code` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Write a TypeScript function to remove duplicate objects from an array  |
| Q17 | `code` / `claude-haiku-5-5` | `balanced` / `` | `text_summary_qa` | Write a SQL query to retrieve the five highest-paid employees in each  |
| Q20 | `code` / `claude-haiku-5-5` | `reasoning` / `gpt-6-luna` | `deep_reasoning_math` | Refactor this function to improve readability and reduce its time comp |
| Q21 | `code` / `claude-haiku-5-5` | `code` / `` | `coding_debug` | Write unit tests for a JWT authentication middleware. |
| Q22 | `code` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Convert this JavaScript async function into TypeScript with proper int |
| Q23 | `reasoning` / `gpt-6-luna` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | A bat and a ball cost $1.10 together. The bat costs $1 more than the b |
| Q24 | `reasoning` / `gpt-6-luna` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | If five machines produce five components in five minutes, how long wil |
| Q25 | `reasoning` / `gpt-6-luna` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | A train travels 120 km in 90 minutes. What is its average speed in km/ |
| Q26 | `reasoning` / `gpt-6-luna` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | A product costs ₹2,500 after a 20% discount. What was its original pri |
| Q27 | `reasoning` / `gpt-6-luna` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Find the next number: 2, 6, 12, 20, 30, 42, ? Explain the pattern. |
| Q28 | `reasoning` / `gpt-6-luna` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Three people finish a task in 12 days. How many days would six people  |
| Q29 | `reasoning` / `gpt-6-luna` | `economy` / `claude-haiku-5-5` | `trivial_chitchat` | If the probability of an event is 0.2, what is the probability that it |
| Q30 | `reasoning` / `gpt-6-luna` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | A company has 120 employees. 60% use Python, 45% use JavaScript, and 2 |
| Q32 | `reasoning` / `gpt-6-luna` | `reasoning` / `` | `deep_reasoning_math` | Design a multi-tenant LLM gateway supporting 10,000 API keys, usage tr |
| Q33 | `reasoning` / `gpt-6-luna` | `balanced` / `` | `text_summary_qa` | Explain how to prevent duplicate billing when an LLM streaming request |
| Q34 | `reasoning` / `gpt-6-luna` | `balanced` / `` | `text_summary_qa` | Design a reliable retry strategy for an LLM provider that returns inte |
| Q35 | `reasoning` / `gpt-6-luna` | `economy` / `` | `trivial_chitchat` | How would you handle concurrent balance deductions across multiple app |
| Q36 | `reasoning` / `gpt-6-luna` | `balanced` / `` | `text_summary_qa` | Evaluate PostgreSQL pgvector versus Qdrant for a production RAG system |
| Q37 | `reasoning` / `gpt-6-luna` | `balanced` / `` | `text_summary_qa` | Design a secure system for storing and rotating encrypted upstream pro |
| Q38 | `reasoning` / `gpt-6-luna` | `balanced` / `` | `text_summary_qa` | Explain the failure scenarios when Redis becomes unavailable while dis |
| Q39 | `reasoning` / `gpt-6-luna` | `reasoning` / `` | `deep_reasoning_math` | Design an observability architecture using OpenTelemetry, Langfuse, an |
| Q40 | `reasoning` / `gpt-6-luna` | `code` / `` | `coding_debug` | A service passes all unit tests but fails under 200 concurrent request |
| Q43 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Classify these tickets as billing, technical, or account-related: "Pay |
| Q46 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Determine whether this customer message is positive, negative, or neut |
| Q48 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Rewrite this message professionally: "Hey, I can't come today because  |
| Q50 | `balanced` / `claude-haiku-5-5` | `reasoning` / `gpt-6-luna` | `deep_reasoning_math` | Summarize the differences between supervised and unsupervised learning |
| Q51 | `economy` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Translate "The deployment has been completed successfully" into Hindi. |

## 5. Ambiguous Stress Prompts (Manual Review, 8)

| ID | Expected Tier / Model | Actual Tier / Model | Actual Task | Query |
|---|---|---|---|---|
| Q53 | `code` / `claude-haiku-5-5` | `balanced` / `claude-haiku-5-5` | `text_summary_qa` | Explain recursion, then write a Python implementation of factorial usi |
| Q54 | `reasoning` / `gpt-6-luna` | `reasoning` / `gpt-6-luna` | `deep_reasoning_math` | Calculate the time complexity of this nested loop and explain why it i |
| Q55 | `economy` / `claude-haiku-5-5` | `economy` / `claude-haiku-5-5` | `structured_json_extract` | Return the answer to 125 multiplied by 48 as JSON with a single `resul |
| Q56 | `reasoning` / `gpt-6-luna` | `balanced` / `` | `text_summary_qa` | I have a Python API that is slow. Identify likely bottlenecks and sugg |
| Q57 | `code` / `claude-haiku-5-5` | `reasoning` / `` | `deep_reasoning_math` | Write a SQL query and explain why an index would improve its performan |
| Q58 | `reasoning` / `gpt-6-luna` | `balanced` / `` | `text_summary_qa` | Compare two approaches for solving a problem, calculate their complexi |
| Q59 | `balanced` / `claude-haiku-5-5` | `economy` / `claude-haiku-5-5` | `structured_json_extract` | Generate a valid JSON configuration for a FastAPI application with Pos |
| Q60 | `code` / `claude-haiku-5-5` | `reasoning` / `` | `deep_reasoning_math` | Write a Python algorithm to find the shortest path in a weighted graph |

## 6. Failed Requests & Timeouts (15)

| ID | Status | Error |
|---|---:|---|
| Q17 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q21 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q32 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q33 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q34 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q35 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q36 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q37 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q38 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q39 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q40 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q56 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q57 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q58 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
| Q60 | 500 | `ValidationError: 1 validation error for ChatMessage
content
  String should have at least 1 character [type=string_too_short, input_value='', input_type=str]
    For further information visit https://errors.pydantic.dev/2.14/v/string_too_short` |
