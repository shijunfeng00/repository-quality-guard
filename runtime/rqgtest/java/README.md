# Java native Case SDK (development candidate)

This Java 17+ SDK provides **two user Case roots** (`TestCase<I,O>` and
`StatefulTestCase<S,I,O>`), a single `TestUnit`, typed expected results and a
compiler annotation processor. It does **not** depend on Python, RQG, or JNI.

Every concrete Case must be directly derived from one standard root and carry
`@CaseContract`. Four methods (`getEntrypoint`, `getInputData`,
`getOutputData`, `equals`) are mandatory; the compiler enforces missing/wrong
implementations. The processor rejects indirect roots and unannotated leaves when enabled. The
execution engine additionally rejects non-annotated and indirect Cases, even
if consumers disable annotation processing. The Java language does not prove
independent Oracle provenance: that belongs to an external quality auditor.

Run `java/scripts/verify_contract.sh` from the repository checkout. It builds
an installable development JAR using standard JDK tools, compiles independent
positive/negative consumer Case sources and executes real production functions.
No JUnit dependency is needed for this *core* verification. The separate JUnit
Jupiter 5.11.4 adapter was verified with the actual Console Standalone Engine,
including native PASS/FAIL exit codes and rejection of plain `@Test` registration.
Maven/Gradle dependency resolution and offline packaging remain unverified;
this SDK must not be advertised as a published Java language release.

The optional `java/junit-jupiter` adapter exposes `JupiterCases.dynamicTests(...)`
for a JUnit Jupiter `@TestFactory`. It validates registrations before native
JUnit discovery and forwards the actual execution exclusively to `TestUnit`.
Maven/Gradle coordinates and tagged positive/negative JUnit fixtures are
included. Run `java/scripts/verify_junit_jupiter.sh` with the real
`RQGTEST_JUNIT_STANDALONE` JAR. Maven 3.9.9 model validation passes offline,
but a real Maven package/install is still blocked by uncached plugins and
transitive dependencies; Gradle remains untested. Never count stand-in JUnit
API stubs as native tests.

Async entrypoints returning JDK `CompletionStage<T>` may be wrapped with
`AsyncEntrypoint.normal(...)`; state operations use `AsyncEntrypoint.stateful(...)`.
The bridge awaits completion before Oracle comparison and before running the next
stateful step. Exceptions are unwrapped; interruption is preserved. This uses
only the JDK and never submits a Case directly to a background runner.
