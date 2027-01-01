# P4.6 Administrative API Authentication Report (OIDC / JWT)

Date: 2027-01-01 | Branch: `p4.6/production-security-operational-readiness` | Baseline: `p4.5/database-efficiency-production-audit` (`0c5e1ef`)

## 1. Implemented Architecture

- **OIDC / JWT Verifier (`src/llm_playground/helpers/oidc_jwt.py`):**
  - Verifies `RS256` cryptographic signatures against RSA public keys loaded from `OIDC_JWKS_URL` (SSRF-checked via `assert_public_egress`) or `OIDC_JWKS_JSON`.
  - Enforces `iss == settings.oidc_issuer`, `settings.oidc_audience in aud`, `exp > now`, and `nbf <= now`.
  - Rejects `alg="none"`, missing `kid`, unknown `kid`, missing `sub`, and unrecognized roles.
  - Supports **signing-key rotation**: `JWKSCache.get_key()` automatically refreshes the JWKS once on an unknown `kid`.
- **Management Principal & RBAC (`src/llm_playground/helpers/auth.py`):**
  - `get_management_principal()` verifies `Authorization: Bearer <JWT>` and enforces RBAC (`platform_admin`, `tenant_admin`, `developer`, `auditor`).
  - Explicitly rejects inference virtual keys (`Bearer llmp_...`) with `HTTP 403`.
  - Rejects cross-tenant `X-Tenant-ID` overrides for non-`platform_admin` roles with `HTTP 403`.
  - `OIDC_REQUIRED=true` disables static `X-Admin-Key` fallback.

## 2. Verification Evidence

- `tests/test_p46_auth_reconciliation_dr.py::test_p46_oidc_jwt_auth_rotation_and_negative_cases`:
  - Valid `tenant_admin` & rotated `k2` `auditor` JWTs accepted.
  - Expired `exp`, future `nbf`, wrong `iss`, wrong `aud`, unknown role, tampered signature, `alg="none"`, and `Bearer llmp_...` all rejected (`401`/`403`).
  - RBAC permission enforcement verified (`auditor` allowed `audit.read`, denied `keys.write`).
