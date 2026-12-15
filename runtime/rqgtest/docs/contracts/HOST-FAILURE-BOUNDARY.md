# Host build and process failure boundary

rqgtest controls the invocation of declared `TestCase` / `StatefulTestCase` operations and records their **observable, returned outcomes**. It is not a compiler, static-code auditor, signal supervisor, or replacement for a language-native test scheduler.

- **Compiler / linker / type-check failure:** the host build fails. No rqgtest sample ledger is fabricated, and no test `FAIL`/`INVALID` record is required.
- **Uncaught fatal signal / process crash / termination:** the native test process exits abnormally; CTest, Vitest, Bun, Cargo, Go test, or the CI gate decides that the run did not complete. rqgtest does not install SIGSEGV/SIGABRT/SIGTERM handlers, swallow the exit, or report a made-up result for unfinished samples.
- **Recoverable language-level exception / error:** handled only where an existing Case's declared outcome contract calls for it; unexpected production exceptions may produce an observable sample failure while the process remains alive.
- **Oracle mismatch or thrown Oracle:** an executed sample yields its contractual `FAIL` or `INVALID` outcome; these are not claims that the developer's source code failed a quality audit.

A project can separately run its original native tests and migrated rqgtest Cases. Pre-existing failing tests remain failing project tests; never rewrite their input or expected output to make migration pass.
