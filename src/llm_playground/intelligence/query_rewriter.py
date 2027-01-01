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


_COMPRESS_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bi\s+would\s+(?:really\s+)?appreciate\s+it\s+if\s+you\s+could\s+", re.I), ""),
    (re.compile(r"\bplease\s+be\s+advised\s+that\s+", re.I), ""),
    (re.compile(r"\bin\s+order\s+to\b", re.I), "to"),
    (re.compile(r"\bdue\s+to\s+the\s+fact\s+that\b", re.I), "because"),
    (re.compile(r"\bat\s+this\s+point\s+in\s+time\b", re.I), "now"),
    (re.compile(r"\bfor\s+the\s+purpose\s+of\b", re.I), "for"),
    (re.compile(r"\bwith\s+regard\s+to\b", re.I), "about"),
    (re.compile(r"\bin\s+the\s+event\s+that\b", re.I), "if"),
    (re.compile(r"\bhas\s+the\s+ability\s+to\b", re.I), "can"),
    (re.compile(r"\bis\s+able\s+to\b", re.I), "can"),
    (re.compile(r"\bas\s+soon\s+as\s+possible\b", re.I), "ASAP"),
)


@dataclass(frozen=True, slots=True)
class CompressionResult:
    """Result of deterministic lossless prompt compression (compressed text stays untrusted)."""

    messages: list[dict[str, str]]
    applied: bool
    strategy: str
    reason: str
    original_tokens: int
    compressed_tokens: int
    tokens_saved: int
    constraints_preserved: bool
    protected_segments_preserved: bool


def compress_prompt_losslessly(
    messages: list[dict[str, str]],
    *,
    enabled: bool = True,
) -> CompressionResult:
    """Compress verbose prose deterministically while preserving protected blocks & constraints."""
    if not enabled or not messages:
        return CompressionResult(
            messages=messages,
            applied=False,
            strategy="noop",
            reason="disabled_or_empty",
            original_tokens=0,
            compressed_tokens=0,
            tokens_saved=0,
            constraints_preserved=True,
            protected_segments_preserved=True,
        )

    last_user_idx = -1
    for idx in range(len(messages) - 1, -1, -1):
        if messages[idx].get("role") == "user":
            last_user_idx = idx
            break
    if last_user_idx == -1:
        return CompressionResult(
            messages=messages,
            applied=False,
            strategy="noop",
            reason="no_user_message",
            original_tokens=0,
            compressed_tokens=0,
            tokens_saved=0,
            constraints_preserved=True,
            protected_segments_preserved=True,
        )

    original = messages[last_user_idx].get("content", "")
    orig_tokens = estimate_tokens(original)

    def _noop(reason: str) -> CompressionResult:
        return CompressionResult(
            messages=messages,
            applied=False,
            strategy="noop",
            reason=reason,
            original_tokens=orig_tokens,
            compressed_tokens=orig_tokens,
            tokens_saved=0,
            constraints_preserved=True,
            protected_segments_preserved=True,
        )

    if len(original.strip()) <= 40:
        return _noop("short_query")
    if _PURE_STRUCTURED_RE.search(original):
        return _noop("skip_code_or_structured")
    if _EXACT_PRESERVE_RE.search(original):
        return _noop("skip_exact_constraint")

    masked, segments, token_prefix = _extract_protected_segments(original)
    compressed = masked
    for pat, repl in _COMPRESS_PHRASES:
        compressed = pat.sub(repl, compressed)
    compressed = re.sub(r"!{2,}", "!", compressed)
    compressed = re.sub(r"\?{2,}", "?", compressed)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in compressed.strip().splitlines()]
    compressed = "\n".join(lines)
    compressed = re.sub(r"\n{3,}", "\n\n", compressed)
    if len(compressed) >= 1 and not compressed.startswith(token_prefix):
        compressed = compressed[0].upper() + compressed[1:]

    candidate = _restore_protected_segments(compressed, segments, token_prefix)
    prot_ok = all(seg in candidate for seg in segments)
    const_ok = _constraints_preserved(original, candidate)
    cand_tokens = estimate_tokens(candidate)

    if not prot_ok or not const_ok or cand_tokens > orig_tokens:
        return CompressionResult(
            messages=messages,
            applied=False,
            strategy="fallback_original",
            reason="validation_failed",
            original_tokens=orig_tokens,
            compressed_tokens=orig_tokens,
            tokens_saved=0,
            constraints_preserved=const_ok,
            protected_segments_preserved=prot_ok,
        )

    if len(candidate) >= len(original):
        return _noop("no_reduction")

    updated = [dict(m) for m in messages]
    updated[last_user_idx]["content"] = candidate
    return CompressionResult(
        messages=updated,
        applied=True,
        strategy="lossless_phrase_compress",
        reason="compressed_verbose_prose",
        original_tokens=orig_tokens,
        compressed_tokens=cand_tokens,
        tokens_saved=max(0, orig_tokens - cand_tokens),
        constraints_preserved=True,
        protected_segments_preserved=True,
    )
