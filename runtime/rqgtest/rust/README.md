# rqgtest Rust SDK (development)

The user-facing contracts are `TestCase` and `StatefulTestCase` with four methods each.
`run_case` and `run_stateful_case` own production calls, expected observations, Oracle and failure ledger.
The Rust `Result::Err` is a typed error; panics are reported INVALID and do not silently pass.

Run `cargo test --offline --manifest-path rust/Cargo.toml` from the repository root.
This SDK does not use Python, C FFI, or a foreign test runner. See `docs/languages/rust.md` for usage.

Use `rqgtest_case!(name, CaseValue)` or `rqgtest_stateful_case!(name, StatefulCaseValue)`
to register a typed rqgtest Case with the Cargo/libtest scheduler. Native `#[test]`
functions do not produce rqgtest sample ledgers, and cannot be passed to these macros.
