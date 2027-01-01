# P4.4 Security Findings & Verification Report

Date: 2027-01-01 | Branch: `p4.4/perf-security-recovery-hardening`

## 1. Security Review Findings Matrix

| ID | Area | Severity | Exploitability | Affected Component | Evidence / Verification | Remediation / Status |
|---|---|---|---|---|---|---|
| **SEC-F01** | Upstream Policy Rejection Taxonomy | Low | Low | `api/clients/openai_compatible.py` | `A086`/`A089`/`A093` upstream `400` guardrail blocks map to `502` `PROVIDER_ERROR` with `0` retries/fallback. | **Accepted for P4.4**; add dedicated `UPSTREAM_POLICY_REJECTION` code in P5 observability refinement. |
| **SEC-F02** | Static Management Auth Keys | Medium | Low (VPC/Internal) | `helpers/auth.py` | Management plane uses `MANAGEMENT_API_KEY` / `TENANT_MANAGEMENT_KEYS` rather than OIDC/JWT. | **Accepted for internal VPC**; migrate to OIDC/JWT before external SSO exposure. |
| **SEC-F03** | Default Bind Address (`S104`) | Low | Low | `config.py:24` | `host="0.0.0.0"` flagged by `ruff --select S`. | Documented in `docs/security-exception-register.md`; restrict behind TLS ingress. |
| **SEC-F04** | SSRF / DNS Rebinding | Critical (Mitigated) | Mitigated | `helpers/security.py`, `helpers/egress.py` | Verified by `SEC-001..024` (`test_qa_p0_billing_and_security.py`): private/IMDS/IPv6 blocked, DNS pinned, redirects disabled. | **Verified PASS** |
| **SEC-F05** | Tenant & RBAC Isolation | Critical (Mitigated) | Mitigated | `dao/*`, `services/governance_service.py`, `helpers/auth.py` | Verified by `AUTH-001..012`, `TEN-001..010`, deactivated tenant `403` guard (`test_qa_audit_regressions.py`). | **Verified PASS** |
| **SEC-F06** | Secret & PII Telemetry Leakage | High (Mitigated) | Mitigated | `helpers/observability.py`, `services/governance_service.py` | Verified by `test_p44_hardening_and_recovery.py` (`_sanitize_metric_attrs` strips `prompt`, `api_key`, `user_id`). | **Verified PASS** |
