# Observable outcomes, not fabricated language exceptions (SPEC-06)

The v0.2.4 Python `Outcome` has `RETURN` and `EXCEPTION`; source `core/case.py:11-16`, `core/unit.py:150-180`. Under RETURN, unexpected thrown exception is sample FAIL; under EXCEPTION, expected thrown exception is compared by `equals`; wrong or missing exception is FAIL; comparator failure/non-boolean is INVALID. `StatefulTestCase` additionally supports a step-local expected exception class.

Cross-language mapping is **explicit**:

| Language family | Native target outcome | Mapping policy |
|---|---|---|
| Python | `return`, raised `Exception`/cancellation | Preserve exact 0.2.4 behavior |
| C++ / Java | return, typed exception | Map thrown exception when expected, retain type name/diagnostic |
| C | returned status/out parameter | Ordinary returned data; no automatic exception invented |
| Go | `(T, error)` or panic | `error` is a native returned value until Case explicitly declares expected-error mapping; panic is exceptional outcome |
| Rust | `Result<T,E>` or unwind panic | `Result::Err` is a native return variant unless Case declares expected-error mapping; panic is not silently conflated with Err |
| TS/JS | return, throw, Promise rejection | Native exception/rejection mapped using explicit outcome policy |

Framework construction/registration failure, malformed Case, input stream error, Oracle failure and environment/toolchain inability are distinguished from a production assertion failure; execution report may contain partial sample observations plus a top-level `invalid`. An unavailable language runtime is NOT VERIFIED, never a zero-sample PASS.
