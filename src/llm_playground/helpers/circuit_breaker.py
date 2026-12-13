import threading
import time
from dataclasses import dataclass


@dataclass(slots=True)
class _CircuitState:
    state: str = "CLOSED"  # CLOSED | OPEN | HALF_OPEN
    failures: int = 0
    opened_at: float = 0.0


class ProviderCircuitBreaker:
    """Per-provider/connection circuit breaker to prevent retry storms on 503/timeouts."""

    def __init__(self, *, failure_threshold: int = 5, recovery_seconds: float = 30.0) -> None:
        self._threshold = failure_threshold
        self._recovery_seconds = recovery_seconds
        self._lock = threading.Lock()
        self._circuits: dict[str, _CircuitState] = {}

    def allow_request(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            circuit = self._circuits.get(key)
            if circuit is None or circuit.state == "CLOSED":
                return True
            if circuit.state == "OPEN":
                if now - circuit.opened_at >= self._recovery_seconds:
                    circuit.state = "HALF_OPEN"
                    return True
                return False
            # HALF_OPEN allows probe
            return True

    def record_success(self, key: str) -> None:
        with self._lock:
            self._circuits[key] = _CircuitState(state="CLOSED", failures=0, opened_at=0.0)

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            circuit = self._circuits.setdefault(key, _CircuitState())
            circuit.failures += 1
            if circuit.failures >= self._threshold or circuit.state == "HALF_OPEN":
                circuit.state = "OPEN"
                circuit.opened_at = now

    def get_state(self, key: str) -> str:
        with self._lock:
            circuit = self._circuits.get(key)
            return circuit.state if circuit else "CLOSED"
