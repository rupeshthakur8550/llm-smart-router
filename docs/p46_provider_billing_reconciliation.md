# P4.6 External Provider Billing Reconciliation Report

Date: 2027-01-01 | Branch: `p4.6/production-security-operational-readiness`

## 1. Implemented Reconciliation Architecture (`src/llm_playground/services/billing_reconciliation.py`)

- **Provider Billing Adapters (`ProviderBillingAdapter`):**
  - `OpenAIUsageBillingAdapter`: normalizes OpenAI org usage/cost buckets (`cost_usd` -> integer `micro_usd`, UTC timestamps).
  - `AnthropicUsageBillingAdapter`: normalizes Anthropic usage/cost reports (`cost_cents` -> integer `micro_usd`).
  - `UnsupportedBillingAdapter`: explicit operational marker (`supports_billing_api = False`) for self-hosted engines (e.g., Ollama, vLLM, TGI) or providers without an org billing API.
- **Idempotent Reconciliation (`BillingReconciliationService`):**
  - Preserves the internal `usage_logs` / `virtual_keys` ledger as the authoritative gateway accounting source (never overwrites internal usage records with external estimates).
  - Reconciles `SETTLED_UNCERTAIN` reservations via `GovernanceService.reconcile_verified_usage()` using deterministic `uuid5` keys from `(provider_code, external_id)`.
  - Emits `BillingMismatchItem` entries for cost discrepancies beyond tolerance and missing internal records, and writes an `AuditEventRecord` (`billing.external_reconciled`) for every batch.

## 2. Operational Limitations

- Providers/engines without an organization billing API (`UnsupportedBillingAdapter`) rely on gateway token estimation and `SETTLED_UNCERTAIN` conservative holds.
- Automated periodic polling of external provider billing APIs is an operational scheduler/cron integration on top of `BillingReconciliationService`.
