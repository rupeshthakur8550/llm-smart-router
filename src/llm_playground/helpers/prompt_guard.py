import re

from fastapi import HTTPException

_MAX_PROMPT_CHARS = 32_000
_MAX_EMBEDDING_ITEMS = 128
_MAX_EMBEDDING_ITEM_CHARS = 8_000
_MIN_UNIQUE_RATIO = 0.12
_REPEAT_PHRASE_RE = re.compile(r"(\b\w+\b)(?:\s+\1){19,}", re.IGNORECASE)


def estimate_tokens(text: str) -> int:
    """Fast conservative token count estimate (~4 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def estimate_messages_tokens(messages: list[dict[str, str]]) -> int:
    """Estimate total input tokens across chat messages."""
    return sum(estimate_tokens(m.get("content", "")) + 4 for m in messages)


def validate_prompt_hygiene(messages: list[dict[str, str]]) -> None:
    """Reject spam padding, degenerate repetition, and oversized payloads before LLM calls."""
    total_chars = sum(len(m.get("content", "")) for m in messages)
    if total_chars > _MAX_PROMPT_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"Prompt exceeds maximum allowed length ({_MAX_PROMPT_CHARS} chars).",
        )

    for msg in messages:
        if msg.get("role") != "user":
            continue
        text = msg.get("content", "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="User message cannot be blank.")

        if _REPEAT_PHRASE_RE.search(text):
            raise HTTPException(
                status_code=400,
                detail="Degenerate repetitive input detected and blocked.",
            )

        words = re.findall(r"\w+", text.lower())
        if len(words) >= 60:
            unique_ratio = len(set(words)) / len(words)
            if unique_ratio < _MIN_UNIQUE_RATIO:
                raise HTTPException(
                    status_code=400,
                    detail="Low-entropy spam/padding input detected and blocked.",
                )


def validate_embeddings_input(inputs: list[str]) -> int:
    """Validate embedding batch size and item bounds; return estimated total tokens."""
    if not inputs:
        raise HTTPException(status_code=422, detail="Embeddings input cannot be empty.")
    if len(inputs) > _MAX_EMBEDDING_ITEMS:
        raise HTTPException(
            status_code=400,
            detail=f"Embedding batch exceeds maximum of {_MAX_EMBEDDING_ITEMS} items.",
        )

    total_tokens = 0
    for item in inputs:
        if len(item) > _MAX_EMBEDDING_ITEM_CHARS:
            raise HTTPException(
                status_code=400,
                detail=f"Embedding item exceeds {_MAX_EMBEDDING_ITEM_CHARS} characters.",
            )
        total_tokens += estimate_tokens(item)
    return total_tokens
