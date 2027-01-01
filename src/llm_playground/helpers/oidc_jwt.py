"""OIDC / JWT verification with JWKS key rotation for administrative endpoints."""

from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import HTTPException

from llm_playground.config import Settings
from llm_playground.helpers.security import SecurityError, assert_public_egress, validate_base_url

_ALLOWED_ROLES = frozenset({"platform_admin", "tenant_admin", "developer", "auditor"})
_MAX_JWKS_BYTES = 256 * 1024  # 256 KiB response size cap


@dataclass(frozen=True, slots=True)
class AdminPrincipalClaims:
    """Verified OIDC/JWT claims for an administrative principal."""

    subject: str
    tenant_id: str
    project_id: str
    roles: tuple[str, ...]


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


def _rsa_key_from_jwk(jwk: dict[str, Any]) -> rsa.RSAPublicKey:
    n = int.from_bytes(_b64url_decode(str(jwk["n"])), "big")
    e = int.from_bytes(_b64url_decode(str(jwk["e"])), "big")
    return rsa.RSAPublicNumbers(e=e, n=n).public_key()


class JWKSCache:
    """Thread-safe JWKS key cache supporting automatic rotation refresh on unknown `kid`."""

    def __init__(self, *, allow_private_urls: bool = True) -> None:
        self._lock = threading.Lock()
        self._keys: dict[str, rsa.RSAPublicKey] = {}
        self._source_sig: str = ""
        self._allow_private = allow_private_urls

    def load_jwks_dict(self, payload: dict[str, Any], *, source_sig: str = "") -> None:
        parsed: dict[str, rsa.RSAPublicKey] = {}
        for jwk in payload.get("keys", []):
            if jwk.get("kty") == "RSA" and jwk.get("kid") and jwk.get("n") and jwk.get("e"):
                parsed[str(jwk["kid"])] = _rsa_key_from_jwk(jwk)
        with self._lock:
            self._keys = parsed
            if source_sig:
                self._source_sig = source_sig

    def refresh(self, settings: Settings) -> None:
        if settings.oidc_jwks_json:
            try:
                payload = json.loads(settings.oidc_jwks_json)
            except ValueError as exc:
                raise HTTPException(status_code=401, detail="Malformed OIDC JWKS payload.") from exc
            self.load_jwks_dict(payload, source_sig=settings.oidc_jwks_json)
            return
        if not settings.oidc_jwks_url:
            raise HTTPException(status_code=401, detail="OIDC JWKS source is not configured.")
        allow_priv = settings.allow_private_base_urls and self._allow_private
        try:
            validate_base_url(settings.oidc_jwks_url, allow_private=allow_priv)
            assert_public_egress(settings.oidc_jwks_url, allow_private=allow_priv)
        except SecurityError as exc:
            raise HTTPException(status_code=401, detail="Invalid OIDC JWKS URL.") from exc

        try:
            resp = httpx.get(settings.oidc_jwks_url, timeout=5.0, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=401, detail="OIDC JWKS endpoint unavailable.") from exc
        if 300 <= resp.status_code < 400:
            raise HTTPException(status_code=401, detail="OIDC JWKS redirects are disallowed.")
        if resp.status_code != 200 or len(resp.content) > _MAX_JWKS_BYTES:
            raise HTTPException(status_code=401, detail="Invalid OIDC JWKS response.")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise HTTPException(status_code=401, detail="Malformed OIDC JWKS JSON.") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=401, detail="Malformed OIDC JWKS structure.")
        self.load_jwks_dict(payload, source_sig=settings.oidc_jwks_url)

    def get_key(self, kid: str, settings: Settings) -> rsa.RSAPublicKey:
        source_sig = settings.oidc_jwks_json or settings.oidc_jwks_url
        with self._lock:
            key = self._keys.get(kid) if self._source_sig == source_sig else None
        if key is not None:
            return key
        # Signing-key rotation or cold cache: refresh once and re-lookup.
        self.refresh(settings)
        with self._lock:
            key = self._keys.get(kid)
        if key is None:
            raise HTTPException(status_code=401, detail="Unknown JWT signing key.")
        return key


_DEFAULT_JWKS_CACHE = JWKSCache()


def verify_management_jwt(
    token: str,
    *,
    settings: Settings,
    jwks_cache: JWKSCache | None = None,
    now_ts: int | None = None,
) -> AdminPrincipalClaims:
    """Verify RS256 signature, issuer, audience, exp, nbf, and RBAC roles."""
    if not settings.oidc_issuer or not settings.oidc_audience:
        raise HTTPException(status_code=401, detail="OIDC issuer/audience not configured.")

    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Malformed JWT.")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        claims = json.loads(_b64url_decode(payload_b64))
        signature = _b64url_decode(sig_b64)
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid JWT encoding.") from exc

    if header.get("alg") != "RS256" or not header.get("kid"):
        raise HTTPException(status_code=401, detail="Unsupported JWT algorithm or missing kid.")

    cache = jwks_cache or _DEFAULT_JWKS_CACHE
    pub_key = cache.get_key(str(header["kid"]), settings)
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    try:
        pub_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise HTTPException(status_code=401, detail="Invalid JWT signature.") from exc

    now = now_ts if now_ts is not None else int(datetime.now(UTC).timestamp())
    if claims.get("iss") != settings.oidc_issuer:
        raise HTTPException(status_code=401, detail="Invalid JWT issuer.")

    aud = claims.get("aud")
    aud_list = [aud] if isinstance(aud, str) else (aud if isinstance(aud, list) else [])
    if settings.oidc_audience not in aud_list:
        raise HTTPException(status_code=401, detail="Invalid JWT audience.")

    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or int(exp) <= now:
        raise HTTPException(status_code=401, detail="JWT has expired.")

    nbf = claims.get("nbf")
    if nbf is not None and (not isinstance(nbf, (int, float)) or int(nbf) > now):
        raise HTTPException(status_code=401, detail="JWT is not yet valid.")

    raw_roles = claims.get("roles") or claims.get("role") or []
    if isinstance(raw_roles, str):
        raw_roles = [raw_roles]
    roles = tuple(str(r) for r in raw_roles if str(r) in _ALLOWED_ROLES)
    if not roles:
        raise HTTPException(status_code=403, detail="Insufficient management role.")

    sub = str(claims.get("sub") or "").strip()
    if not sub:
        raise HTTPException(status_code=401, detail="JWT missing subject claim.")

    tenant_id = str(claims.get("tenant_id") or "").strip()
    if "platform_admin" not in roles and not tenant_id:
        raise HTTPException(status_code=403, detail="Tenant claim required for non-platform role.")

    return AdminPrincipalClaims(
        subject=sub,
        tenant_id=tenant_id or "default",
        project_id=str(claims.get("project_id") or "default"),
        roles=roles,
    )
