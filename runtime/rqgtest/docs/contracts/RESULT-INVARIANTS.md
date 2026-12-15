# Source-preserving result ledger and exit semantics (SPEC-07)

For Python 0.2.4, `SampleResult(name,status,detail)` is immutable; `BatchResult(samples, invalid)` computes `passed` by counting PASS and `succeeded` only when there is >=1 sample, all PASS and no `invalid`. `TestRunFailure(report)` retains every sample. Source: `core/result.py:8-50`; tests: `test_contract_edge.py:test_report_exception_preserves_samples`, `test_public_semantics_12.py:test_12_ordered_failure_report_serializes_complete_ledger`.

No default PASS for an empty report; no deletion of earlier PASS/FAIL when an input or oracle iterator later errors; must preserve explicit INVALID marker for framework failures. The wire protocol distinguishes sample-level status PASS/FAIL/INVALID from run-level `invalid`, and `succeeded` is exactly the result invariant above. Cross-language runtimes must never reinterpret a failed or malformed run as success.

Current Python CLI: exit 0 iff nonempty all-PASS and no invalid; exit 1 iff normal run with failing samples but no run invalid; exit 2 iff collection/discovery/environment/source mismatch or run invalid. Source: `run.py:268-292`; tests `test_cli_discovery.py:test_bad_selected_module_fails_instead_of_zero_pass`, `test_partial_oracle_failure_preserves_prior_samples`. Other SDK exit conventions may differ at native scheduler level, but shared protocol verdicts must not.
