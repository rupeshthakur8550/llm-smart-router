"""Versioned evaluation dataset framework, classifier metrics, and rewriter eval (P3.1-P3.7)."""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from llm_playground.helpers.prompt_guard import estimate_tokens
from llm_playground.helpers.query_router import classify_query_intent
from llm_playground.intelligence.query_rewriter import rewrite_query_adaptively

SplitName = Literal["train", "val", "test"]
_DATASETS_DIR = Path(__file__).resolve().parent / "datasets"
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_NEGATION_RE = re.compile(
    r"\b(no|not|never|without|except|exclude|must not|do not)\b", re.IGNORECASE
)
_CODE_URL_RE = re.compile(r"(```[\s\S]*?```|https?://\S+)")


def wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Return 95% Wilson score confidence interval (low, high) in [0.0, 1.0]."""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


@dataclass(frozen=True, slots=True)
class EvalExample:
    """Single labeled evaluation case for routing, classification, and rewriting."""

    id: str
    prompt: str
    expected_task: str
    expected_tier: str
    complexity: str
    required_capabilities: tuple[str, ...]
    protected_constraints: tuple[str, ...]
    min_quality_score: float
    language: str
    eval_method: str
    split: SplitName
    group_id: str = ""


@dataclass(frozen=True, slots=True)
class ClassMetrics:
    """Per-class precision, recall, F1, and support."""

    label: str
    precision: float
    recall: float
    f1: float
    support: int


@dataclass(frozen=True, slots=True)
class ClassificationReport:
    """Deterministic classification evaluation report with Wilson CI & confusion matrix."""

    dataset_version: str
    split: str
    total: int
    accuracy: float
    accuracy_ci_95: tuple[float, float]
    macro_f1: float
    weighted_f1: float
    per_class: dict[str, ClassMetrics]
    confusion_matrix: dict[str, dict[str, int]]


@dataclass(frozen=True, slots=True)
class RewriteEvalReport:
    """Deterministic query rewriting evaluation report (P3.7)."""

    dataset_version: str
    total: int
    rewritten_count: int
    protected_segment_preservation_rate: float
    numeric_constraint_preservation_rate: float
    negation_preservation_rate: float
    harmful_rewrite_rate: float
    avg_token_reduction: float
    latency_p95_ms: float


@dataclass(frozen=True, slots=True)
class EvalDataset:
    """Versioned, reproducible evaluation dataset."""

    version: str
    examples: tuple[EvalExample, ...]

    def by_split(self, split: SplitName) -> tuple[EvalExample, ...]:
        return tuple(ex for ex in self.examples if ex.split == split)

    def by_task(self, task: str) -> tuple[EvalExample, ...]:
        return tuple(ex for ex in self.examples if ex.expected_task == task)

    def verify_integrity(self) -> None:
        seen_ids: set[str] = set()
        group_splits: dict[str, str] = {}
        for ex in self.examples:
            if ex.id in seen_ids:
                raise ValueError(f"Duplicate eval example id: {ex.id}")
            seen_ids.add(ex.id)
            if not (0.0 <= ex.min_quality_score <= 1.0):
                raise ValueError(f"Invalid min_quality_score on {ex.id}")
            gid = ex.group_id or ex.id
            prev_split = group_splits.get(gid)
            if prev_split is not None and prev_split != ex.split:
                raise ValueError(f"Group leakage: group_id={gid} in {prev_split} and {ex.split}")
            group_splits[gid] = ex.split


def load_eval_dataset(version: str = "2026-12-v1") -> EvalDataset:
    """Load a versioned evaluation dataset deterministically from JSON."""
    filename = "eval_v1.json" if version == "2026-12-v1" else f"{version}.json"
    path = _DATASETS_DIR / filename
    raw = json.loads(path.read_text(encoding="utf-8"))
    examples = tuple(
        EvalExample(
            id=str(item["id"]),
            prompt=str(item["prompt"]),
            expected_task=str(item["expected_task"]),
            expected_tier=str(item["expected_tier"]),
            complexity=str(item["complexity"]),
            required_capabilities=tuple(str(c) for c in item.get("required_capabilities", [])),
            protected_constraints=tuple(str(c) for c in item.get("protected_constraints", [])),
            min_quality_score=float(item.get("min_quality_score", 0.70)),
            language=str(item.get("language", "en")),
            eval_method=str(item.get("eval_method", "exact_tier")),
            split=item["split"],
            group_id=str(item.get("group_id", item["id"])),
        )
        for item in raw["examples"]
    )
    ds = EvalDataset(version=str(raw["version"]), examples=examples)
    ds.verify_integrity()
    return ds


def evaluate_classifier_baseline(
    dataset: EvalDataset,
    *,
    split: SplitName | None = None,
) -> ClassificationReport:
    """Measure deterministic L0+semantic classifier tier accuracy, macro-F1, and CI."""
    items = dataset.by_split(split) if split is not None else dataset.examples
    if not items:
        return ClassificationReport(
            dataset_version=dataset.version,
            split=split or "all",
            total=0,
            accuracy=0.0,
            accuracy_ci_95=(0.0, 0.0),
            macro_f1=0.0,
            weighted_f1=0.0,
            per_class={},
            confusion_matrix={},
        )

    labels = sorted({ex.expected_tier for ex in items})
    tp: dict[str, int] = {lbl: 0 for lbl in labels}
    fp: dict[str, int] = {lbl: 0 for lbl in labels}
    fn: dict[str, int] = {lbl: 0 for lbl in labels}
    confusion: dict[str, dict[str, int]] = {g: {p: 0 for p in labels} for g in labels}
    correct = 0

    for ex in items:
        intent = classify_query_intent([{"role": "user", "content": ex.prompt}])
        pred = intent.tier
        gold = ex.expected_tier
        confusion.setdefault(gold, {})[pred] = confusion.get(gold, {}).get(pred, 0) + 1
        if pred == gold:
            correct += 1
            tp[gold] = tp.get(gold, 0) + 1
        else:
            fp[pred] = fp.get(pred, 0) + 1
            fn[gold] = fn.get(gold, 0) + 1

    per_class: dict[str, ClassMetrics] = {}
    f1_sum = 0.0
    weighted_sum = 0.0
    for lbl in labels:
        p = tp[lbl] / (tp[lbl] + fp[lbl]) if (tp[lbl] + fp[lbl]) > 0 else 0.0
        r = tp[lbl] / (tp[lbl] + fn[lbl]) if (tp[lbl] + fn[lbl]) > 0 else 0.0
        f1 = (2 * p * r / (p + r)) if (p + r) > 0 else 0.0
        support = tp[lbl] + fn[lbl]
        per_class[lbl] = ClassMetrics(
            label=lbl,
            precision=round(p, 4),
            recall=round(r, 4),
            f1=round(f1, 4),
            support=support,
        )
        f1_sum += f1
        weighted_sum += f1 * support

    return ClassificationReport(
        dataset_version=dataset.version,
        split=split or "all",
        total=len(items),
        accuracy=round(correct / len(items), 4),
        accuracy_ci_95=wilson_interval(correct, len(items)),
        macro_f1=round(f1_sum / len(labels), 4),
        weighted_f1=round(weighted_sum / len(items), 4),
        per_class=per_class,
        confusion_matrix=confusion,
    )


def evaluate_query_rewriter(
    dataset: EvalDataset,
    *,
    split: SplitName | None = None,
) -> RewriteEvalReport:
    """Evaluate protected-segment, numeric, and negation preservation + latency (P3.7)."""
    items = dataset.by_split(split) if split is not None else dataset.examples
    if not items:
        return RewriteEvalReport(dataset.version, 0, 0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0)

    rewritten_count = 0
    seg_ok = 0
    num_ok = 0
    neg_ok = 0
    harmful = 0
    token_diffs: list[int] = []
    latencies_ms: list[float] = []

    for ex in items:
        msgs = [{"role": "user", "content": ex.prompt}]
        t0 = time.perf_counter()
        res = rewrite_query_adaptively(msgs, enabled=True)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        out_text = res.messages[-1]["content"] if res.messages else ex.prompt
        if res.rewritten:
            rewritten_count += 1

        orig_segs = _CODE_URL_RE.findall(ex.prompt)
        seg_preserved = all(seg in out_text for seg in orig_segs)
        orig_nums = _NUMBER_RE.findall(ex.prompt)
        num_preserved = all(n in out_text for n in orig_nums)
        orig_negs = [m.lower() for m in _NEGATION_RE.findall(ex.prompt)]
        out_lower = out_text.lower()
        neg_preserved = all(neg in out_lower for neg in orig_negs)

        if seg_preserved:
            seg_ok += 1
        if num_preserved:
            num_ok += 1
        if neg_preserved:
            neg_ok += 1
        if not (seg_preserved and num_preserved and neg_preserved):
            harmful += 1
        token_diffs.append(estimate_tokens(ex.prompt) - estimate_tokens(out_text))

    latencies_ms.sort()
    p95_idx = min(len(latencies_ms) - 1, max(0, math.ceil(0.95 * len(latencies_ms)) - 1))
    n = len(items)
    return RewriteEvalReport(
        dataset_version=dataset.version,
        total=n,
        rewritten_count=rewritten_count,
        protected_segment_preservation_rate=round(seg_ok / n, 4),
        numeric_constraint_preservation_rate=round(num_ok / n, 4),
        negation_preservation_rate=round(neg_ok / n, 4),
        harmful_rewrite_rate=round(harmful / n, 4),
        avg_token_reduction=round(sum(token_diffs) / n, 3),
        latency_p95_ms=round(latencies_ms[p95_idx], 3),
    )
