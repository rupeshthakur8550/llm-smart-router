import base64
import hashlib
import hmac
import ipaddress
import logging
import secrets
import socket
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

_log = logging.getLogger(__name__)

# Stable fallback seed used ONLY when no ENCRYPTION_KEY is configured (development).
# A fixed seed keeps stored credentials decryptable across restarts and worker processes;
# a random per-process key silently corrupts them. Production requires a real key (the
# config validator rejects a missing ENCRYPTION_KEY), so this seed never runs there.
_DEV_FALLBACK_SEED = "llm-playground-dev-insecure-encryption-seed"


class SecurityError(ValueError):
    """Raised when a URL or credential fails security validation."""


def _derive_fernet_key(secret: str | None) -> bytes:
    """Derive a valid 32-byte URL-safe base64 Fernet key from a secret string."""
    if not secret:
        _log.warning(
            "No ENCRYPTION_KEY set; using an insecure fixed development key. "
            "Set ENCRYPTION_KEY before storing real provider credentials."
        )
        secret = _DEV_FALLBACK_SEED
    try:
        Fernet(secret.encode("utf-8"))
        return secret.encode("utf-8")
    except (ValueError, TypeError):
        digest = hashlib.sha256(secret.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)


class CredentialCipher:
    """Symmetric Fernet cipher for encrypting and masking provider API keys."""

    def __init__(self, secret: str | None = None) -> None:
        self._fernet = Fernet(_derive_fernet_key(secret))

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a plaintext API key into a UTF-8 token."""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt an encrypted API key token."""
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise SecurityError("Failed to decrypt stored credential.") from exc


def generate_virtual_key(*, pepper: str = "") -> tuple[str, str, str]:
    """Generate a new virtual API key, returning (raw_key, key_prefix, key_hash)."""
    raw_key = f"llmp_{secrets.token_urlsafe(24)}"
    key_prefix = f"{raw_key[:10]}...{raw_key[-4:]}"
    return raw_key, key_prefix, hash_virtual_key(raw_key, pepper=pepper)


def hash_virtual_key(raw_key: str, *, pepper: str = "") -> str:
    """Return HMAC-SHA256 hex digest using server pepper for defense-in-depth."""
    if pepper:
        return hmac.new(
            pepper.encode("utf-8"),
            raw_key.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def mask_api_key(api_key: str | None) -> str:
    """Return a masked representation of an API key, never exposing the full secret."""
    if not api_key:
        return ""
    if len(api_key) <= 8:
        return "*" * len(api_key)
    return f"{api_key[:4]}{'*' * (len(api_key) - 8)}{api_key[-4:]}"


def assert_public_egress(url: str | None, *, allow_private: bool = True) -> None:
    """Re-check an already-stored base URL right before an outbound call is made.

    SSRF defense in depth (CWE-918): `validate_base_url` runs when a connection is saved,
    but DNS can change before the request is made. Calling this immediately before building
    the HTTP client shrinks the rebind window to the gap between this check and connect.

    ponytail: this is a re-resolve-and-check, not true IP pinning. A resolver that rebinds
    within that millisecond gap still wins; pin the resolved IP into the transport to close
    it fully. Proportionate here because only authenticated management users set base_url.
    """
    if allow_private or not url:
        return
    parsed = urlparse(url.strip())
    if parsed.hostname:
        _assert_public_host(parsed.hostname)


def validate_base_url(url: str, *, allow_private: bool = True) -> str:
    """Validate base URL scheme and optionally block private/loopback SSRF targets."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise SecurityError("Base URL must use http or https scheme.")
    if not parsed.netloc or not parsed.hostname:
        raise SecurityError("Base URL must include a valid host.")
    if parsed.username or parsed.password:
        raise SecurityError("Base URL must not embed credentials.")

    if not allow_private:
        if parsed.scheme != "https":
            raise SecurityError("HTTPS is required for external provider URLs.")
        _assert_public_host(parsed.hostname)

    return url.strip().rstrip("/")


def _assert_public_host(hostname: str) -> None:
    """Reject loopback, private, link-local, and metadata IP addresses."""
    lowered = hostname.lower()
    if lowered in {
        "localhost",
        "127.0.0.1",
        "::1",
        "0.0.0.0",
        "metadata.google.internal",
        "169.254.169.254",
    }:
        raise SecurityError(f"Private or metadata host '{hostname}' is not allowed.")

    try:
        ip_obj = ipaddress.ip_address(hostname)
        _check_ip_public(ip_obj, hostname)
        return
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        # Fail closed (CWE-918): a host we cannot resolve now may resolve to an internal
        # address when the provider request is actually made. Do not admit the unknown.
        raise SecurityError(f"Could not resolve host '{hostname}' to verify it is public.") from exc

    if not infos:
        raise SecurityError(f"Host '{hostname}' did not resolve to any address.")

    for info in infos:
        addr = info[4][0]
        ip_obj = ipaddress.ip_address(addr)
        _check_ip_public(ip_obj, hostname)


def _check_ip_public(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, hostname: str) -> None:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        _check_ip_public(ip_obj.ipv4_mapped, hostname)
        return
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
    ):
        raise SecurityError(f"Resolved IP for '{hostname}' is in a restricted network range.")


_ENC_PREFIX = "enc::"
_SENSITIVE_KEY_PARTS = (
    "secret",
    "password",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "authorization",
    "auth_header",
    "x-api-key",
    "credential",
)


def _is_sensitive_config_key(key: str) -> bool:
    normalized = key.strip().lower()
    return any(part in normalized for part in _SENSITIVE_KEY_PARTS)


def encrypt_config_secrets(
    config: dict[str, object], cipher: CredentialCipher
) -> dict[str, object]:
    """Recursively encrypt sensitive string values in connection additional_config."""
    encrypted: dict[str, object] = {}
    for key, value in config.items():
        if isinstance(value, dict):
            encrypted[key] = encrypt_config_secrets(value, cipher)
        elif isinstance(value, str) and value and _is_sensitive_config_key(key):
            if value.startswith(_ENC_PREFIX):
                encrypted[key] = value
            else:
                encrypted[key] = f"{_ENC_PREFIX}{cipher.encrypt(value)}"
        else:
            encrypted[key] = value
    return encrypted


def decrypt_config_secrets(
    config: dict[str, object], cipher: CredentialCipher
) -> dict[str, object]:
    """Recursively decrypt enc:: values in connection additional_config."""
    decrypted: dict[str, object] = {}
    for key, value in config.items():
        if isinstance(value, dict):
            decrypted[key] = decrypt_config_secrets(value, cipher)
        elif isinstance(value, str) and value.startswith(_ENC_PREFIX):
            decrypted[key] = cipher.decrypt(value[len(_ENC_PREFIX) :])
        else:
            decrypted[key] = value
    return decrypted


def redact_config_secrets(config: dict[str, object]) -> dict[str, object]:
    """Recursively redact sensitive or encrypted fields before returning connection config."""
    redacted: dict[str, object] = {}
    for key, value in config.items():
        if isinstance(value, dict):
            redacted[key] = redact_config_secrets(value)
        elif _is_sensitive_config_key(key) or (
            isinstance(value, str) and value.startswith(_ENC_PREFIX)
        ):
            redacted[key] = "***REDACTED***" if value else ""
        else:
            redacted[key] = value
    return redacted
