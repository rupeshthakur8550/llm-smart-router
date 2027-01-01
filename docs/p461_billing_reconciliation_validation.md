# P4.6.1 Billing Reconciliation Validation Report

Date: 2027-01-01 | Branch: `p4.6.1/production-gate-closure`

## 1. Reconciliation Hardening & Verification

- **Individual vs. Aggregate Granularity (`services/billing_reconciliation.py`):**
  - `ExternalUsageRecord` carries `granularity: Literal["request", "aggregate"]`, `provider_request_id`, `provider_account_id`, and `usage_period`.
  - Aggregate billing records (`granularity="aggregate"`) are recorded as `aggregate_variances` (`BillingMismatchItem(reason="aggregate_variance")`) and **never** attributed to or settled against individual reservations (`test_p461_aggregate_billing_never_settles_individual_and_concurrent_reconcile`).
- **Multi-Worker Conflicting Reconciliation:**
  - 4 concurrent workers calling `reconcile_verified_usage()` on the same `SETTLED_UNCERTAIN` reservation result in **exact 1** success and **3** safe no-ops via atomic `WHERE status = 'SETTLED_UNCERTAIN'` CAS.
- **Duplicate Batch, Mismatch & Missing Internal Records:**
  - Verified in `test_p46_external_provider_billing_reconciliation_and_dr`: duplicate external IDs ignored, internal `usage_logs` preserved, mismatches & missing internal records reported, and `AuditEventRecord` (`billing.external_reconciled`) persisted.
