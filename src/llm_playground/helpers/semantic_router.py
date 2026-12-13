import math
import re
from collections import Counter

_TOKEN_RE = re.compile(r"[a-z0-9_]+")

_TASK_EXEMPLARS: dict[str, tuple[str, ...]] = {
    "trivial_chitchat": (
        "hi hello how are you doing today",
        "thanks for the help appreciate it",
        "good morning ok got it bye",
    ),
    "structured_json_extract": (
        "extract the customer name invoice total and date into json",
        "convert these notes into a structured table or yaml schema",
        "parse this text and return valid json fields",
    ),
    "text_summary_qa": (
        "summarize this article into clear key takeaways",
        "rewrite this paragraph so it sounds professional and clear",
        "explain the difference between these two concepts in plain language",
    ),
    "coding_debug": (
        "why does my async worker deadlock on database connection pool checkout",
        "fix the race condition and memory leak in this fastapi endpoint",
        "write unit tests and refactor this python service module",
    ),
    "deep_reasoning_math": (
        "compare cap theorem trade offs for geo replicated consensus systems",
        "evaluate threat boundaries and multi tenant isolation in distributed architecture",
        "derive the mathematical proof and analyze asymptotic time complexity",
    ),
}


def _vectorize(text: str) -> dict[str, float]:
    tokens = _TOKEN_RE.findall(text.lower())
    if not tokens:
        return {}
    bigrams = [f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1)]
    counts = Counter(tokens + bigrams)
    norm = math.sqrt(sum(v * v for v in counts.values()))
    if norm == 0.0:
        return {}
    return {k: v / norm for k, v in counts.items()}


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    return sum(val * b.get(key, 0.0) for key, val in a.items())


class LocalSemanticClassifier:
    """Zero-dependency local vector-similarity classifier for hybrid routing."""

    def __init__(self, *, min_confidence: float = 0.12) -> None:
        self._min_confidence = min_confidence
        self._exemplars: dict[str, list[dict[str, float]]] = {
            task: [_vectorize(ex) for ex in examples] for task, examples in _TASK_EXEMPLARS.items()
        }

    def classify(self, text: str) -> str | None:
        vec = _vectorize(text)
        if not vec:
            return None

        best_task: str | None = None
        best_score = 0.0
        for task, ex_vecs in self._exemplars.items():
            score = max(_cosine(vec, ex) for ex in ex_vecs)
            if score > best_score:
                best_score = score
                best_task = task

        if best_score >= self._min_confidence:
            return best_task
        return None
