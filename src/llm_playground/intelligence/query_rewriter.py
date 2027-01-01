import re
from dataclasses import dataclass
from uuid import uuid4

from llm_playground.helpers.prompt_guard import estimate_tokens

REWRITE_VERSION = "2026-12-v1"

_PURE_STRUCTURED_RE = re.compile(
    r"^\s*(?:```[\s\S]*```|[\{\[][\s\S]*[\}\]]|(?:SELECT|INSERT|UPDATE|DELETE|WITH)\b[\s\S]+)$",
    re.IGNORECASE,
)
_EXACT_PRESERVE_RE = re.compile(
    r"\b(translate|verbatim|exact\s+text|exact\s+quote|json\s+only|sql\s+only)\b",
    re.IGNORECASE,
)
_PROTECTED_SEGMENT_RE = re.compile(
    r"```[\s\S]*?```|`[^`\n]+`|https?://\S+|\"[^\"\n]{2,}\"|'[^'\n]{2,}'",
)
_FILLER_PREFIX_RE = re.compile(
    r"^(?:hi|hello|hey)(?:\s+there)?[,!\s]+(?:i\s+just\s+wanted\s+to\s+ask[,:\s]*)?"
    r"|^(?:please\s+)?(?:could|can|would)\s+you\s+(?:please\s+|kindly\s+)?",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_NEGATION_RE = re.compile(
    r"\b(?:no|not|never|none|without|cannot|can't|don't|do\s+not|must\s+not)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class RewriteResult:
    """Result of protected-segment adaptive query rewriting (rewritten text stays untrusted)."""

    messages: list[dict[str, str]]
    original_query: str
    rewritten_query: str
    applied: bool
    strategy: str
    reason: str
    confidence: float
    original_tokens: int
    rewritten_tokens: int
    constraints_preserved: bool
    protected_segments_preserved: bool
    rewrite_version: str = REWRITE_VERSION

    @property
    def rewritten(self) -> bool:
        """Backward-compatible alias for `applied`."""
        return self.applied


def _extract_protected_segments(text: str) -> tuple[str, list[str], str]:
    segments: list[str] = []
    token_prefix = f"__SEG_{uuid4().hex[:8]}_"

    def _replace(match: re.Match[str]) -> str:
        idx = len(segments)
        segments.append(match.group(0))
        return f"{token_prefix}{idx}__"

    return _PROTECTED_SEGMENT_RE.sub(_replace, text), segments, token_prefix


def _restore_protected_segments(text: str, segments: list[str], token_prefix: str) -> str:
    restored = text
    for idx, seg in enumerate(segments):
        restored = restored.replace(f"{token_prefix}{idx}__", seg)
    return restored


def _constraints_preserved(original: str, candidate: str) -> bool:
    orig_nums = sorted(_NUMBER_RE.findall(original))
    cand_nums = sorted(_NUMBER_RE.findall(candidate))
    if orig_nums != cand_nums:
        return False
    orig_negs = len(_NEGATION_RE.findall(original))
    cand_negs = len(_NEGATION_RE.findall(candidate))
    return cand_negs >= orig_negs


def rewrite_query_adaptively(
    messages: list[dict[str, str]],
    *,
    enabled: bool = True,
) -> RewriteResult:
    """Deterministically normalize natural-language segments while preserving protected content."""
    if not enabled or not messages:
        return RewriteResult(
            messages=messages,
            original_query="",
            rewritten_query="",
            applied=False,
            strategy="noop",
            reason="disabled_or_empty",
            confidence=1.0,
            original_tokens=0,
            rewritten_tokens=0,
            constraints_preserved=True,
            protected_segments_preserved=True,
        )

    last_user_idx = -1
    for idx in range(len(messages) - 1, -1, -1):
        if messages[idx].get("role") == "user":
            last_user_idx = idx
            break
    if last_user_idx == -1:
        return RewriteResult(
            messages=messages,
            original_query="",
            rewritten_query="",
            applied=False,
            strategy="noop",
            reason="no_user_message",
            confidence=1.0,
            original_tokens=0,
            rewritten_tokens=0,
            constraints_preserved=True,
            protected_segments_preserved=True,
        )

    original = messages[last_user_idx].get("content", "")
    orig_tokens = estimate_tokens(original)

    def _noop(reason: str) -> RewriteResult:
        return RewriteResult(
            messages=messages,
            original_query=original,
            rewritten_query=original,
            applied=False,
            strategy="noop",
            reason=reason,
            confidence=1.0,
            original_tokens=orig_tokens,
            rewritten_tokens=orig_tokens,
            constraints_preserved=True,
            protected_segments_preserved=True,
        )

    if len(original.strip()) <= 24:
        return _noop("short_or_clear")
    if _PURE_STRUCTURED_RE.search(original):
        return _noop("skip_code_or_structured")
    if _EXACT_PRESERVE_RE.search(original):
        return _noop("skip_exact_constraint")

    masked, segments, token_prefix = _extract_protected_segments(original)
    # Collapse horizontal whitespace outside protected blocks while preserving newlines
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in masked.strip().splitlines()]
    normalized = "\n".join(lines)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)

    stripped = normalized
    for _ in range(2):
        next_val = _FILLER_PREFIX_RE.sub("", stripped).strip()
        if next_val == stripped:
            break
        stripped = next_val
    if len(stripped) >= 12 and not stripped.startswith(token_prefix):
        normalized = stripped[0].upper() + stripped[1:]

    candidate = _restore_protected_segments(normalized, segments, token_prefix)
    prot_ok = all(seg in candidate for seg in segments)
    const_ok = _constraints_preserved(original, candidate)
    cand_tokens = estimate_tokens(candidate)

    if not prot_ok or not const_ok or cand_tokens > orig_tokens:
        return RewriteResult(
            messages=messages,
            original_query=original,
            rewritten_query=original,
            applied=False,
            strategy="fallback_original",
            reason="validation_failed",
            confidence=0.0,
            original_tokens=orig_tokens,
            rewritten_tokens=orig_tokens,
            constraints_preserved=const_ok,
            protected_segments_preserved=prot_ok,
        )

    if candidate == original:
        return _noop("already_clean")

    updated = [dict(m) for m in messages]
    updated[last_user_idx]["content"] = candidate
    return RewriteResult(
        messages=updated,
        original_query=original,
        rewritten_query=candidate,
        applied=True,
        strategy="protected_segment_normalize",
        reason="normalized_and_de_filled",
        confidence=0.95,
        original_tokens=orig_tokens,
        rewritten_tokens=cand_tokens,
        constraints_preserved=True,
        protected_segments_preserved=True,
    )
