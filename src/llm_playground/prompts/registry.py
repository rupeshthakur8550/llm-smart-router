import json
from dataclasses import dataclass
from pathlib import Path

_PROFILES_PATH = Path(__file__).with_name("profiles.json")


@dataclass(frozen=True, slots=True)
class PromptProfile:
    """Trusted gateway-owned role and output policy profile."""

    id: str
    role: str
    domain: str
    priorities: tuple[str, ...]
    avoidances: tuple[str, ...]
    output_contract: str
    default_max_tokens: int
    version: str = "1"


def _load_profiles(path: Path = _PROFILES_PATH) -> dict[str, PromptProfile]:
    raw_items: list[dict[str, object]] = json.loads(path.read_text(encoding="utf-8"))
    profiles: dict[str, PromptProfile] = {}
    for item in raw_items:
        pid = str(item["id"])
        profiles[pid] = PromptProfile(
            id=pid,
            role=str(item["role"]),
            domain=str(item["domain"]),
            priorities=tuple(str(x) for x in item.get("priorities", [])),  # type: ignore[attr-defined]
            avoidances=tuple(str(x) for x in item.get("avoidances", [])),  # type: ignore[attr-defined]
            output_contract=str(item["output_contract"]),
            default_max_tokens=int(item["default_max_tokens"]),  # type: ignore[arg-type]
            version=str(item.get("version", "1")),
        )
    return profiles


PROMPT_PROFILES: dict[str, PromptProfile] = _load_profiles()


def get_prompt_profile(role_id: str) -> PromptProfile:
    """Return a trusted PromptProfile by ID, falling back to general_assistant."""
    return PROMPT_PROFILES.get(role_id, PROMPT_PROFILES["general_assistant"])
