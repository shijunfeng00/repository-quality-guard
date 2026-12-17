# Rust

The Rust crate uses `TestCase` and `StatefulTestCase` (four required methods) and their corresponding
`run_case` / `run_stateful_case` entrypoints. Each returns a typed PASS / FAIL / INVALID ledger.
For stateful tests, `get_enterpoint` creates one production object; `StateStep::apply` modifies that
same object in order. `Result::Err` is distinct from a panic; the latter is INVALID.

Compile and run the actual production cases with:

```sh
cargo test --offline --manifest-path rust/Cargo.toml
```

See `rust/tests/behavior.rs` for runnable examples and compiler-enforced associated types. Ordinary
`#[test]` functions in this crate host the rqgtest runner; they are not themselves rqgtest Cases.

For native selection, register with `rqgtest_case!(name, CaseValue)` or
`rqgtest_stateful_case!(name, CaseValue)` and run `cargo test --offline name`.
The macros require a real `TestCase` / `StatefulTestCase` implementation at compile time.
Rust SDK is verified with edition 2021 and Rust 1.99.1; earlier versions are not claimed.

For a fixed-version offline consumer, unpack the distributable `.crate` archive
and use the unpacked directory as the dependency path. Set the exact version
requirement to the `package.version` in that directory’s `Cargo.toml`.
After calling `run_case`, use `to_result_v1(&batch, case_id, target, &[source_path])`
to generate a `rqgtest/result/v1` JSON ledger. The SDK reads each source file
and computes its SHA-256; no supplied digest is trusted. The report includes the
actual `rustc` version captured at build time. See `rust/tests/result_protocol.rs`.
