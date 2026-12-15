# PROTO-05/06 implementation-boundary review (2026-10-30)

Status: 0.2.5 architecture-and-conformance *prototypes*, not claims of 0.3.0 native language completion.

- **Common wire contract**, not common execution library: only `protocol/result-v1.schema.json`, Golden Fixtures and normative behavioral documentation are shared; no C FFI, shared `.so`, Python interpreter, JNI bridge or RQG import.
- **Native minimal code**: `node/src/index.ts` defines abstract standard Case types and an initial controlled TestUnit; C++17 `native-probes/cpp/contract.hpp` implements an isolated typed CRTP experiment. The C++ header is explicitly NOT the production C++ SDK, and the Node implementation is a development candidate, not the complete 0.2.6 milestone.
- **Responsibility split**: user Case supplies production callable, inputs, independent expected and equality; only TestUnit invokes the target. Existing JUnit/Go/Cargo/CTest/Vitest tools may in future *dispatch* a Case and present a result; they never substitute direct native `@Test`/`it()` callbacks for Case execution. RQG owns deep Oracle independence and implementation-coupling analysis.
- **No unnecessary public hierarchy**: no TestExecutor interfaces, plugin hierarchy, CLI execution wrapper or dynamic FFI. Node has one exported shared abstract base, two standard concrete Case categories and final frozen TestUnit dispatch; no native runner layer yet. C++ experiment uses C++17 `std::apply` and static assertions, no virtual method dispatch; it needs a separate production design to capture full StatefulTestCase behavior.
- **Known enforcement boundary**: TS requires `tsc --noEmit`; JS checkJs is OPEN. TS abstract inheritance alone cannot statically prevent an intermediate derived Case; Node constructor enforces direct root at runtime. C++ probe proves signatures only when `run()` is instantiated. It does NOT prove a user Oracle's semantic independence or guarantee all noncompiling programs have no other errors.
- **No change to 0.2.4 Python**: no Python core source or TestUnit scheduling changes; the original API and regressions are independent of native prototypes.

## Conformance methodology

- TypeScript 5.8.3: one valid Case, five genuine compiler-rejected contracts; indirect subclass *compiles* but is intentionally rejected on construction. Node executes correct, behavior-broken and private-refactored variants, plus INVALID Oracle and empty stream negative samples.
- C++17: GCC and Clang compile valid Case and deliberate behavior-breaking binary; compile-time errors for missing `equals`, wrong entrypoint, wrong Oracle return; compile and run with an unrelated internal helper refactored away. Tests use real compiler exit codes, not grep-based fake compiler results; error text is only checked for intended failure category.
- Reproducing these proofs does **not** imply full Java, Go, C, Rust, JS, TS native language milestones are DONE. Each future SDK is gated separately by its own DAG requirements, fresh consumers, native stateful semantics, result-v1 emission and toolchain evidence.
