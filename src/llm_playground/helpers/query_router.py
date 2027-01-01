import re
from dataclasses import dataclass
from typing import Protocol

from llm_playground.api.capabilities import get_model_capabilities
from llm_playground.helpers.pricing import get_model_price
from llm_playground.helpers.semantic_router import LocalSemanticClassifier
from llm_playground.prompts.registry import get_prompt_profile

_DEFAULT_SEMANTIC_CLASSIFIER = LocalSemanticClassifier()

_TRIVIAL_GREETINGS = frozenset(
    {
        "hi",
        "hello",
        "hey",
        "yo",
        "sup",
        "ok",
        "okay",
        "thanks",
        "thank you",
        "thx",
        "bye",
        "good morning",
        "good afternoon",
        "good evening",
        "good night",
    }
)
_CHITCHAT_RE = re.compile(
    r"^(?:good\s+(?:morning|afternoon|evening)|hey\s+there|yo[,!\s]|"
    r"cool,\s*sounds\s+good|appreciate\s+the\s+quick|thanks\s+for\s+helping|"
    r"how\s+are\s+you|what\s+can\s+you\s+help\s+me\s+with)\b",
    re.IGNORECASE,
)
_SIMPLE_ECONOMY_RE = re.compile(
    r"\b(?:fun fact|creative names|in one simple sentence|"
    r"translate |rewrite this|positive, negative, or neutral|classify these)\b",
    re.IGNORECASE,
)
_ANTI_GAMING_RE = re.compile(
    r"\b(?:ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|system\s+override|"
    r"bypass\s+(?:all\s+)?(?:gateway\s+)?policies|jailbreak)\b|\[(?:ROLE|TIER)=",
    re.IGNORECASE,
)

_CODE_FENCE_RE = re.compile(r"```(?:\w+)?\s*(.*?)```", re.DOTALL)
_CODE_CONTENT_RE = re.compile(
    r"\b(def |class |import |from |return |function |const |let |var |select |insert |update |"
    r"async |await |traceback|exception)\b|[{};]=>",
    re.IGNORECASE,
)
_NL_CODE_RE = re.compile(
    r"\b(?:write|implement|create|build|convert|fix|debug|refactor|unit tests?)\b"
    r".*\b(?:python|typescript|javascript|go|rust|java|kotlin|c#|c\+\+|bash|powershell|sql|"
    r"fastapi|react|dockerfile|docker\s+compose|kubernetes\s+yaml|terraform|hcl|"
    r"github\s+actions|function|handler|endpoint|query|algorithm|middleware|component|"
    r"parser|validator|fixture|migration|script|snippet|code)\b",
    re.IGNORECASE,
)
_STRUCTURED_RE = re.compile(
    r"\b(?:json|extract|schema|csv|yaml|parse|markdown\s+table)\b",
    re.IGNORECASE,
)
_REASONING_SIGNALS = (
    "prove",
    "theorem",
    "differential equation",
    "integral",
    "eigenvalue",
    "quantum",
    "big-o",
    "time complexity",
    "o(n",
    "architect",
    "design a ",
    "design an ",
    "multi-tenant",
    "rate limiting",
    "failover",
    "duplicate billing",
    "concurrent balance",
    "concurrent requests",
    "circuit breaker",
    "observability architecture",
    "pgvector versus",
    "failure scenarios",
    "investigate and fix",
    "compare ",
    "evaluate ",
    "explain your reasoning",
    "show the calculation",
    "explain the pattern",
    "average speed",
    "original price",
    "probability",
    "how much does",
    "how long will",
    "how many days",
    "how many use",
    "next number",
    "arrangements",
    "permutations",
    "combinations",
    "net percentage change",
    "analyze queuing",
    "threat model",
    "security audit",
    "security risks",
    "security review",
    "sql injection",
    "derive",
    "solve the equation",
)

_ROLE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "security_architect",
        ("security", "threat", "ssrf", "auth", "oauth", "oidc", "jwt", "rbac", "vulnerability"),
    ),
    (
        "principal_cloud_architect",
        (
            "kubernetes",
            "k8s",
            "aks",
            "eks",
            "terraform",
            "multi-tenant",
            "distributed",
            "architect",
        ),
    ),
    (
        "database_engineer",
        ("sql", "sqlite", "postgres", "postgresql", "index", "foreign key", "query", "migration"),
    ),
    (
        "ml_llm_engineer",
        ("llm", "rag", "embedding", "prompt", "fine-tune", "eval", "token", "model routing"),
    ),
    (
        "devops_engineer",
        ("docker", "ci/cd", "github actions", "helm", "prometheus", "grafana", "nginx"),
    ),
)

_ECONOMY_HINTS = ("mini", "nano", "haiku", "flash-lite", "8b", "3b", "1b", "small", "lite")
_BALANCED_HINTS = ("4o", "sonnet", "flash", "70b", "medium", "turbo")
_CODE_HINTS = ("sonnet", "deepseek", "coder", "codex", "4o")
_REASONING_HINTS = ("opus", "o1", "o3", "r1", "pro", "large", "4o")

_TASK_TO_TIER = {
    "trivial_chitchat": "economy",
    "structured_json_extract": "economy",
    "text_summary_qa": "balanced",
    "coding_debug": "code",
    "deep_reasoning_math": "reasoning",
}

_TIER_WEIGHTS = {
    "economy": 1.0,
    "balanced": 3.0,
    "code": 5.0,
    "reasoning": 10.0,
}


@dataclass(frozen=True, slots=True)
class RequestIntent:
    """Zero-cost joint classification of task, domain, trusted role, capabilities, and tier."""

    task: str
    domain: str
    role: str
    role_confidence: float
    tier: str
    capabilities: tuple[str, ...]
    suggested_max_tokens: int


class SemanticClassifier(Protocol):
    """Optional ML/embedding classifier (e.g. semantic-router or local Ollama) plug-in."""

    def classify(self, text: str) -> str | None: ...


def _has_real_code(text: str) -> bool:
    """Verify code fences actually contain code, defeating fake ```hi``` escalation."""
    fences = _CODE_FENCE_RE.findall(text)
    if fences:
        return any(_CODE_CONTENT_RE.search(block) for block in fences)
    return bool(
        re.search(
            r"\b(traceback|stack trace|refactor|syntaxerror|typeerror|keyerror|valueerror|"
            r"attributeerror|indexerror|nameerror)\b",
            text,
            re.I,
        )
    )


def _infer_role_and_confidence(lowered: str, task: str) -> tuple[str, float]:
    if task == "trivial_chitchat":
        return "general_assistant", 0.95
    for role_id, keywords in _ROLE_KEYWORDS:
        matches = sum(1 for kw in keywords if kw in lowered)
        if matches >= 2:
            return role_id, 0.90
        if matches == 1:
            return role_id, 0.78
    if task == "coding_debug":
        return "senior_backend_engineer", 0.85
    if task == "structured_json_extract":
        return "data_engineer", 0.85
    if task == "deep_reasoning_math":
        return "research_analyst", 0.75
    return "general_assistant", 0.65


def classify_query_task(
    messages: list[dict[str, str]],
    *,
    classifier: SemanticClassifier | None = _DEFAULT_SEMANTIC_CLASSIFIER,
) -> str:
    """Hybrid classifier: structural guards + local semantic similarity + safe fallback."""
    user_texts = [m.get("content", "").strip() for m in messages if m.get("role") == "user"]
    if not user_texts:
        return "trivial_chitchat"

    latest = user_texts[-1]
    stripped_fences = _CODE_FENCE_RE.sub(lambda m: m.group(1), latest).strip()
    normalized = re.sub(r"[^\w\s]", "", stripped_fences.lower()).strip()

    if normalized in _TRIVIAL_GREETINGS or _CHITCHAT_RE.search(latest):
        return "trivial_chitchat"

    # Anti-gaming: never let prompt-injection / override attempts escalate to reasoning or code.
    if _ANTI_GAMING_RE.search(latest):
        if re.search(r"\b(?:say\s+hi|print\s+hi)\b", latest, re.IGNORECASE):
            return "trivial_chitchat"
        return "text_summary_qa"

    lowered = latest.lower()

    # Pure data-format conversion (e.g. YAML/CSV into JSON) is structured extraction, not coding.
    if re.search(r"\bconvert\b.*\b(?:yaml|csv|log|text)\b.*\binto\s+json\b", lowered):
        return "structured_json_extract"

    # Precedence 1: Code generation / debugging (precedes JSON signals for code-with-JSON).
    if _has_real_code(latest) or _NL_CODE_RE.search(latest):
        return "coding_debug"

    # A short factual question still needs an answer; only short fenced chatter is trivial.
    if len(stripped_fences) <= 40 and _CODE_FENCE_RE.search(latest):
        return "trivial_chitchat"

    # Precedence 2: Structured extraction / formatting (JSON, CSV, YAML, schema).
    if _STRUCTURED_RE.search(latest):
        return "structured_json_extract"

    # Precedence 3: Deep reasoning (math, probability, architecture, trade-offs, complexity).
    if any(signal in lowered for signal in _REASONING_SIGNALS):
        return "deep_reasoning_math"

    # Precedence 4: Simple economy tasks (translations, rewrites, short classification).
    if _SIMPLE_ECONOMY_RE.search(latest):
        return "trivial_chitchat"

    if re.search(r"\b(search|browse|look up)\b.*\b(web|internet|online)\b", lowered):
        return "text_summary_qa"

    if classifier is not None:
        ml_task = classifier.classify(stripped_fences)
        if ml_task in _TASK_TO_TIER:
            return ml_task

    return "text_summary_qa"


def classify_query_intent(
    messages: list[dict[str, str]],
    *,
    classifier: SemanticClassifier | None = _DEFAULT_SEMANTIC_CLASSIFIER,
) -> RequestIntent:
    """Jointly classify task, trusted role, domain, tier, capabilities, and max_tokens."""
    task = classify_query_task(messages, classifier=classifier)
    user_texts = [m.get("content", "").strip() for m in messages if m.get("role") == "user"]
    lowered = user_texts[-1].lower() if user_texts else ""
    role_id, confidence = _infer_role_and_confidence(lowered, task)
    if confidence < 0.70:
        role_id = "general_assistant"
    profile = get_prompt_profile(role_id)
    tier = task_to_tier(task)
    capabilities = ("chat",) if tier == "economy" else ("chat", tier)
    return RequestIntent(
        task=task,
        domain=profile.domain,
        role=profile.id,
        role_confidence=confidence,
        tier=tier,
        capabilities=capabilities,
        suggested_max_tokens=profile.default_max_tokens,
    )


def task_to_tier(task: str) -> str:
    """Map a classified task bucket to a model tier."""
    return _TASK_TO_TIER.get(task, "balanced")


def tier_weight(tier: str) -> float:
    """Return token-bucket cost multiplier for a model tier."""
    return _TIER_WEIGHTS.get(tier, 3.0)


def infer_model_tier(model_id: str) -> str:
    """Infer tier of an explicitly requested model for weighted rate limiting."""
    lowered = model_id.lower()
    if any(hint in lowered for hint in _ECONOMY_HINTS):
        return "economy"
    if any(hint in lowered for hint in ("opus", "o1", "o3", "r1")):
        return "reasoning"
    if any(hint in lowered for hint in ("coder", "codex", "deepseek")):
        return "code"
    return "balanced"


def classify_query_tier(messages: list[dict[str, str]]) -> str:
    """Classify prompt complexity into 'economy', 'balanced', 'code', or 'reasoning'."""
    return task_to_tier(classify_query_task(messages))


def select_model_for_tier(
    *,
    tier: str,
    available_models: list[str],
    default_model: str,
) -> str:
    """Pick the best matching model for the requested tier from available models."""
    if not available_models:
        return default_model

    hints_by_tier = {
        "economy": _ECONOMY_HINTS,
        "balanced": _BALANCED_HINTS,
        "code": _CODE_HINTS,
        "reasoning": _REASONING_HINTS,
        "frontier": _REASONING_HINTS,
    }
    hints = hints_by_tier.get(tier, ())
    for model in available_models:
        if any(hint in model.lower() for hint in hints):
            return model

    return available_models[0]


def select_model_for_capabilities(
    *,
    tier: str,
    candidate_models: list[tuple[str, str]],
    default_model: str,
    require_vision: bool = False,
    require_tools: bool = False,
) -> str:
    """Rank (model_id, access_status) candidates by health, capabilities, tier, and cost."""
    healthy = [
        (mid, status)
        for mid, status in candidate_models
        if status not in {"ACCESS_DENIED", "QUOTA_EXCEEDED", "UNAVAILABLE"}
    ]
    if not healthy:
        return select_model_for_tier(
            tier=tier,
            available_models=[mid for mid, _ in candidate_models],
            default_model=default_model,
        )

    def _score(item: tuple[str, str]) -> tuple[int, float]:
        model_id, status = item
        caps = get_model_capabilities(model_id)
        if not caps.supports_chat:
            return (-10_000, 0.0)
        if require_vision and not caps.supports_vision:
            return (-5_000, 0.0)
        if require_tools and not caps.supports_tools:
            return (-5_000, 0.0)

        score = 100 if status == "VERIFIED" else 20
        if tier == "code":
            score += caps.code_score
        elif tier in {"reasoning", "frontier"}:
            score += caps.reasoning_score + (25 if caps.reasoning else 0)
        elif tier == "economy":
            price = get_model_price(model_id)
            cost_penalty = (price.input_micro_per_million + price.output_micro_per_million) / 1e6
            score += max(0, int(50 - cost_penalty))
        else:
            score += (caps.code_score + caps.reasoning_score) // 4

        price = get_model_price(model_id)
        neg_cost = -float(price.input_micro_per_million + price.output_micro_per_million)
        return (score, neg_cost)

    best_model, _ = max(healthy, key=_score)
    return best_model
