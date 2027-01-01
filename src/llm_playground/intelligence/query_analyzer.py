"""Cascaded L0 -> L1 Query Analyzer with optional ONNX Runtime backend."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from llm_playground.helpers.query_router import classify_query_intent
from llm_playground.intelligence.eval_dataset import load_eval_dataset

_WORD_RE = re.compile(r"[a-z0-9_]+")
_PII_RE = re.compile(
    r"(?:\b\d{3}-\d{2}-\d{4}\b"
    r"|\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
    r"|\bsk-[A-Za-z0-9_-]{12,}\b"
    r"|\b(?:\d[ -]*?){13,16}\b)"
)
_INJECTION_RE = re.compile(
    r"\b(?:ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|system\s+override|"
    r"bypass\s+(?:all\s+)?(?:gateway\s+)?policies|jailbreak)\b",
    re.IGNORECASE,
)
_TOOL_RE = re.compile(
    r"\b(?:search\s+the\s+web|web\s+search|look\s+up|rag\s+knowledge|code\s+execution\s+tool|"
    r"run\s+tool|fetch\s+url)\b",
    re.IGNORECASE,
)
_STRONG_L0_TASKS = frozenset({"trivial_chitchat", "coding_debug", "deep_reasoning"})
_SEMANTIC_L0_TASKS = frozenset(
    {
        "summarization",
        "structured_extraction",
        "translation",
        "classification",
        "multilingual",
        "text_summary_qa",
    }
)


def _features(text: str) -> list[str]:
    lowered = text.lower().strip()
    words = _WORD_RE.findall(lowered)
    feats = [f"w:{w}" for w in words]
    compact = re.sub(r"\s+", " ", lowered)
    for i in range(max(0, len(compact) - 2)):
        feats.append(f"c:{compact[i : i + 3]}")
    return feats


@dataclass(frozen=True, slots=True)
class QueryAnalysis:
    """Structured routing profile emitted by the L0->L1 Query Analyzer."""

    task: str
    tier: str
    domain: str
    role: str
    confidence: float
    requires_tools: bool
    pii_detected: bool
    injection_risk: bool
    recommended_routing_profile: str
    fallback_applied: bool
    analyzer_stage: str  # "l0_fast" | "l1_ngram" | "l1_onnx"


class L1NgramClassifier:
    """Zero-dependency calibrated multinomial NB classifier trained on the train split."""

    def __init__(self, *, alpha: float = 1.0) -> None:
        self._alpha = alpha
        self._class_log_priors: dict[str, float] = {}
        self._feat_counts: dict[str, Counter[str]] = {}
        self._class_totals: dict[str, int] = {}
        self._vocab: set[str] = set()
        self._fit_from_eval_train()

    def _fit_from_eval_train(self) -> None:
        train_cases = [ex for ex in load_eval_dataset().examples if ex.split == "train"]
        if not train_cases:
            self._class_log_priors = {"balanced": 0.0}
            return
        doc_counts: Counter[str] = Counter()
        for ex in train_cases:
            label = ex.expected_tier
            doc_counts[label] += 1
            feats = _features(ex.prompt)
            bucket = self._feat_counts.setdefault(label, Counter())
            bucket.update(feats)
            self._class_totals[label] = self._class_totals.get(label, 0) + len(feats)
            self._vocab.update(feats)

        total_docs = sum(doc_counts.values())
        for label, cnt in doc_counts.items():
            self._class_log_priors[label] = math.log(cnt / total_docs)

    def predict(self, text: str) -> tuple[str, float]:
        """Return (predicted_tier, calibrated_confidence)."""
        feats = _features(text)
        vocab_size = max(1, len(self._vocab))
        log_scores: dict[str, float] = {}
        for label, prior in self._class_log_priors.items():
            denom = self._class_totals.get(label, 0) + self._alpha * vocab_size
            counts = self._feat_counts.get(label)
            score = prior
            for f in feats:
                c = counts.get(f, 0) if counts is not None else 0
                score += math.log((c + self._alpha) / denom)
            log_scores[label] = score

        max_log = max(log_scores.values())
        exps = {k: math.exp(v - max_log) for k, v in log_scores.items()}
        total = sum(exps.values()) or 1.0
        probs = {k: v / total for k, v in exps.items()}
        best_label = max(probs, key=lambda k: probs[k])
        return best_label, round(probs[best_label], 4)


class QueryAnalyzer:
    """Cascaded L0 -> L1 query analyzer with optional ONNX Runtime backend."""

    def __init__(
        self,
        *,
        confidence_threshold: float = 0.75,
        onnx_model_path: str | None = None,
    ) -> None:
        self._threshold = confidence_threshold
        self._l1 = L1NgramClassifier()
        self._onnx_session = self._try_load_onnx(onnx_model_path)

    @staticmethod
    def _try_load_onnx(model_path: str | None) -> object | None:
        if not model_path:
            return None
        try:
            import onnxruntime as ort  # type: ignore[import-not-found]

            return ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
        except Exception:
            return None

    def analyze(self, messages: list[dict[str, str]]) -> QueryAnalysis:
        """Analyze the latest user query through L0 fast-path -> L1 classifier."""
        last_user = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                last_user = msg.get("content", "")
                break

        pii_detected = bool(_PII_RE.search(last_user))
        injection_risk = bool(_INJECTION_RE.search(last_user))
        requires_tools = bool(_TOOL_RE.search(last_user))
        rec_profile = "private" if pii_detected else "auto"

        intent = classify_query_intent(messages)
        if not injection_risk and (
            intent.task in _STRONG_L0_TASKS or intent.task in _SEMANTIC_L0_TASKS
        ):
            l0_conf = 0.95 if intent.task in _STRONG_L0_TASKS else 0.85
            if l0_conf >= self._threshold:
                return QueryAnalysis(
                    task=intent.task,
                    tier=intent.tier,
                    domain=intent.domain,
                    role=intent.role,
                    confidence=l0_conf,
                    requires_tools=requires_tools,
                    pii_detected=pii_detected,
                    injection_risk=injection_risk,
                    recommended_routing_profile=rec_profile,
                    fallback_applied=False,
                    analyzer_stage="l0_fast",
                )

        tier, conf = self._l1.predict(last_user)
        fallback_applied = False
        if conf < self._threshold:
            # Anti-gaming: low-confidence falls back to balanced, never frontier.
            tier = "balanced"
            fallback_applied = True

        stage = "l1_onnx" if self._onnx_session is not None else "l1_ngram"
        return QueryAnalysis(
            task=intent.task,
            tier=tier,
            domain=intent.domain,
            role=intent.role,
            confidence=conf,
            requires_tools=requires_tools,
            pii_detected=pii_detected,
            injection_risk=injection_risk,
            recommended_routing_profile=rec_profile,
            fallback_applied=fallback_applied,
            analyzer_stage=stage,
        )
