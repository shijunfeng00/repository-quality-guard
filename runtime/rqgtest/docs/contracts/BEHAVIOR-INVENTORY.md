# 0.2.4 source-linked behavior inventory (BASE-03)

Checked against immutable `rqgtest-0.2.4-source.zip` and Python 3.13.5. All paths below are relative to release root, exact symbols verified by AST/symbol listing. This is a compatibility inventory, not new 0.3.0 implementation.

| Observable contract | Implementation | Independent existing test |
|---|---|---|
| `ITestCase`, `_DirectLeafMeta`, direct roots, four abstract methods | `src/rqgtest/core/case.py:33-118` | `tests/test_core_contract.py:test_root_is_abstract`, `test_direct_interface_implementation_forbidden`, `test_intermediate_subclass_forbidden` |
| `Outcome.RETURN / EXCEPTION`, `CaseConfig(pool/main)` and frozen metadata | `src/rqgtest/core/case.py:11-89` | `tests/test_core_contract.py:test_exception`, `test_no_extra_public_interface` |
| independent single, multiple, iterator/stream Case invocations | `src/rqgtest/core/unit.py:64-149` | `tests/test_core_contract.py:test_instance`, `test_discard_extra_oracle_is_invalid` |
| async callable / awaitable / cancellation | `src/rqgtest/core/unit.py:32-62,150-181` | `tests/test_async_execution.py:test_async_entry`, `test_cancelled_coroutine_is_sample_failure_not_runner_crash` |
| stateful receiver, constructor/factory and ordered steps | `src/rqgtest/core/unit.py:188-325` | `tests/test_core_contract.py:test_fsm_ordered_transition`, `test_stateful_receiver_matches_oracles` |
| preserved stateful event loop and cleanup | `src/rqgtest/core/unit.py:46-62,188-194` | `tests/test_async_execution.py:test_stateful_preserves_task_and_order_with_sync_method`, `test_unfinished_tasks_are_cancelled_at_case_end` |
| `Outcome` expected/wrong exceptions and Oracle validation | `src/rqgtest/core/unit.py:150-180` | `tests/test_public_semantics_12.py:test_03_expected_exception`, `test_08_wrong_exception` |
| input/oracle pairing; empty/overrun/iterator error | `src/rqgtest/core/unit.py:82-149,194-325` | `tests/test_public_semantics_12.py:test_11_input_iterator_error_retains_previous_results`, `test_core_contract.py:test_discard_extra_oracle_is_invalid` |
| `SampleResult`, `BatchResult`, `TestRunFailure`, every sample retained | `src/rqgtest/core/result.py:8-50` | `tests/test_contract_edge.py:test_report_exception_preserves_samples`, `test_public_semantics_12.py:test_12_ordered_failure_report_serializes_complete_ledger` |
| strict `TestUnit` invocation ownership | `src/rqgtest/core/unit.py:75-85,150-182` | `tests/test_core_contract.py:test_no_extra_public_interface` |
| no silently discarded later samples on ordinary FAIL | `src/rqgtest/core/unit.py:113-149, 290-325` | `tests/test_contract_edge.py:test_later_samples_survive_ordinary_failure`, `tests/test_public_semantics_12.py:test_10_first_divergence_preserves_later_observations` |

Cross-language parity refers to these observable contracts, not to Python internals like tuple+kwargs or asyncio loop objects.
