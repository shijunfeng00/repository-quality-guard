# rqgtest result/v1 (candidate for v0.2.5)

`result-v1.schema.json` is the public cross-language wire schema. `fixtures/valid` and `fixtures/invalid` are *observed-result examples*, not user TestCases. `rqgtest.protocol.validate_result_v1` checks both structural fields and cross-field invariants (total, passed, succeeded, partial ledger). JSON Schema alone cannot express these cross-field invariants. Both the schema and invariants must be respected by every language emitter and RQG consumer.

The v0.2.4 Python `BatchResult` and legacy `--report` remain unchanged. Opt-in CLI `--report-v1 PATH` emits an additional v1 projection **from the same execution**; it never repeats production invocations. `python -m rqgtest.run --report old.json --report-v1 v1.json` is supported. A source snapshot change makes the run invalid in the existing CLI; `case_sha256` records test file bytes rather than promising a proof of arbitrary runtime bindings.

This folder intentionally contains no LLVM/C core, no AST/Graph analyzer, no network schema resolver, and no foreign runtime dependency.
