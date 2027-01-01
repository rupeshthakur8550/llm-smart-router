# P4.6.1 JWT Security Validation Report

Date: 2027-01-01 | Branch: `p4.6.1/production-gate-closure` | Baseline: `p4.6/production-security-operational-readiness` (`2446039`)

## 1. Hardening & Validation Summary

| Security Control | Implementation (`helpers/oidc_jwt.py`, `helpers/auth.py`) | Verification Evidence | Status |
|---|---|---|---|
| **Algorithm Enforcement** | Strictly `RS256` only (`alg="none"` and arbitrary headers rejected with `401`) | `test_p46_oidc_jwt_auth_rotation_and_negative_cases` | **PASS** |
| **JWKS SSRF & Redirects** | `validate_base_url` + `assert_public_egress` + `follow_redirects=False` (3xx rejected `401`) | `test_p461_jwt_jwks_ssrf_redirects_outage_and_route_protection` | **PASS** |
| **JWKS Response Bounds & Outage** | `_MAX_JWKS_BYTES` (256 KiB), 5s timeout, malformed JSON -> `HTTP 401` (never unauthenticated fallback) | `test_p461_jwt_jwks_ssrf_redirects_outage_and_route_protection` | **PASS** |
| **Key Rotation & Unknown `kid`** | Single refresh on unknown `kid`; still-unknown `kid` rejected `401` | `test_p46_oidc_jwt_auth_rotation_and_negative_cases` & `test_p461_...` | **PASS** |
| **Claims (`iss`, `aud`, `exp`, `nbf`, `sub`)** | Strict issuer, audience, expiry, not-before, and subject checks | `test_p46_oidc_jwt_auth_rotation_and_negative_cases` | **PASS** |
| **Tenant Isolation & Role Escalation** | Non-`platform_admin` cannot override `X-Tenant-ID` (`403`); unknown roles rejected (`403`) | `test_p461_jwt_jwks_ssrf_redirects_outage_and_route_protection` | **PASS** |
| **Virtual Key Rejection on Admin API** | `Bearer llmp_...` rejected `403` on management endpoints | `test_p46_oidc_jwt_auth_rotation_and_negative_cases` | **PASS** |
| **`OIDC_REQUIRED=true` Fail-Closed** | Rejects static `X-Admin-Key` with `401` when `OIDC_REQUIRED=true` | `test_p461_jwt_jwks_ssrf_redirects_outage_and_route_protection` | **PASS** |
| **Management Routes Protected** | `/api/v1/keys`, `/api/v1/connections`, `/api/v1/audit-events`, `/api/v1/tenants` all return `401` unauthenticated | `test_p461_jwt_jwks_ssrf_redirects_outage_and_route_protection` | **PASS** |
