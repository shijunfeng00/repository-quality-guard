# rqgtest 0.3.0 — scope derived from 0.2.4

Authoritative behavioral baseline: release ZIP SHA256 `2babc3d1c8f7f4eb9094c1c9da07beb156a4e8d11ecd387b8b83fc5c46550870`.

**Product**: a strongly constrained Case definition and controlled *actual* test execution framework. The v0.2.4 Python implementation is not a disposable prototype. Existing API, input/oracle alignment, partial ledger, exceptions, async/stateful behavior, CLI selection, source integrity and process policy remain supported and are a blocking compatibility contract.

**New target executable test languages**: Python, C (C11), C++ (C++17 or newer), Java, TypeScript, JavaScript, Go, Rust. TSX/JSX are syntax variants of TS/JS, not independent SDKs. CSS/HTML are not executable testing-language backends; production outputs involving DOM/CSS may be verified by a Case written in a supported programming language. No policy checks whether markup text is semantically correct or syntactically valid for its own sake.

**Not a 0.3.0 prerequisite**: RQG's cross-language QG240–246 static auditing, unified AST/Graph, LLVM IR, producer-to-consumer static data flow, comprehensive oracle independence proofs, and arbitrary mutation-testing engines. rqgtest validates only contracts essential to running and accounting for its own tests. RQG remains a separate consumer of independently authenticated evidence.

**No shared C runtime mandate**: language SDKs implement the minimal native invocation/Oracle/error lifecycle, share a versioned wire contract and conformance fixtures, and may adapt official native test scheduler/report interfaces. Native framework test functions may not *replace* required rqgtest TestCase/StatefulTestCase definitions.

**Acceptance**: an SDK is supported only when independent clean-consumer install, true target code execution, compile/type negative examples where the language permits, failure and invalid ledger, and compatible scope selection are reproducibly demonstrated. Each missing toolchain is reported as not verified; never reported as PASS.
