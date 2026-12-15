# Go native Case contract — GO-01 / GO-02

The source declares **Go 1.22** in `go.mod`; this development round tested with
**Go 1.23.2 linux/amd64**. There is no Go 1.22 binary certification yet.
This is a development SDK. Use the local source module without a remote module owner: build its source ZIP with `python scripts/package_go_source.py --source go --output /tmp/rqgtest-go.zip`, register the ZIP in a verified offline bundle, and run `bash install.sh --language go --offline /path/to/bundle --project /path/to/consumer`. The consumer explicitly adds `go mod edit -require=rqgtest@v0.0.0 -replace=rqgtest=./.rqgtest/go` before running `GOPROXY=off GOSUMDB=off go test ./...`. The installer never edits the consumer go.mod.

- `Case[I,O]` and `StatefulCase[S,I,O]` enforce the four typed Case methods.
  The roots `TestCase[I,O]` and `StatefulTestCase[S,I,O]` contribute private
  interface identity markers. Missing methods or wrong signatures fail during
  ordinary Go compilation (five independent negative fixture sources).
- Go's structural embedding allows a nested intermediary to satisfy an
  interface. `Run` / `RunStateful` therefore verify **direct root embedding**
  once before calling any user Case method. They do **not** inspect production
  methods, private fields or source code. This runtime validation supplements
  Go's compile-time type rules; direct embedding itself is not statically proven.
- `StateStep[S,I,O]` refers to a real production operation; the SDK creates
  one receiver with `GetEntrypoint()` and invokes steps in order with the same
  receiver. Expected outputs remain independently provided by the Case.
- Native tests import **separate production fixture files**. Correct behavior,
  deliberately broken behavior and a behavior-preserving implementation change
  are checked for both ordinary and stateful Cases. They never assert private
  member names, implementation source text or internal call counts.
- `go test -run` can select native dispatch tests; `go test ./...` runs runtime
  and compile-fail cases. Tested with `go vet ./...` and `go test -race ./...`.

Native error/panic handling, partial ledgers, v1 results and standard Go test
registration are implemented. Standard `testing.T` schedules compliant Cases;
it cannot replace the user's rqgtest Case. The local `module rqgtest` is still
a development identity, not an owned, published remote module or release tag.
No Python, RQG or cgo is required at runtime.

## GO-03: Execution outcomes and bounded ledgers

`Run` and `RunStateful` preserve the GO-01/02 `[]SampleResult` API, but now
recover production panics as **FAIL** and Oracle panics as **INVALID** without
losing later samples. Explicit bounded forms (`RunWithLimit` and
`RunStatefulWithLimit`) return `BatchResult` containing the complete ledger,
`Invalid` reason and computed `Passed`/`Succeeded`; zero samples cannot pass.

For functions that natively return `(T,error)`, use `FallibleCase` with the same
`TestCase` root, or `FallibleStatefulCase` with the stateful root. Each expected
outcome explicitly declares `OutcomeReturn` or `OutcomeError`, and native Go
`errors.Is` compares declared error sentinels (including wrapped errors).
Returned Go errors are **not** panics. An expected-error Case receiving a panic
fails; a comparator panic is INVALID. Both normal and stateful error mapping
share the same comparison owner.

`StreamCase` uses a typed `Stream[T].Next() (value,ok,error)` protocol.
`RunStream` always requires a positive bound and preserves the partial ledger
on source errors/panics, unequal stream lengths, empty sources or limit
exhaustion. The runner does not use cgo or any Python runtime.

## GO-04: Go testing adapter and selective execution

`Dispatch(t, ...RegisteredCase)` reuses Go's standard `testing.T.Run` and
`go test -run` name matching. `Normal`, `Stateful`, `Fallible`, `Streamed`,
and `StatefulFallible` register typed **rqgtest** Cases; callers cannot
implement `RegisteredCase` themselves (unexported marker). A single native
`TestRQGTestCases(t *testing.T)` dispatches Cases, not user-authored assertion
loops. IDs are nonempty single segments and must be unique per dispatcher.

Examples:

```go
func TestRQGTestCases(t *testing.T) {
    rqgtest.Dispatch(t,
        rqgtest.Normal[[2]int, int]("normal_add", AddCase{}, 100),
        rqgtest.Stateful[*Counter, int, int]("stateful_counter", CounterCase{}, 100),
    )
}
```

`go test -run '^TestRQGTestCases/normal_add$' -json` executes only the selected
Case. For strict selection that **fails on zero matches**, call
`DispatchExact(t, "normal_add", cases...)` from a selected Go test: it validates
the complete batch before running any Case and rejects duplicate IDs even
outside the chosen selection. Native test adapters consume Case results; they do not independently
invoke production APIs or invent Oracle values. These two nodes are native Go
behavioral implementation, **not** module installation/v1 wire-report release
(`GO-05` remains OPEN). Standard `go test` cannot prohibit unrelated native
`TestXxx` functions in arbitrary consumer code; they simply are not recognized
as compliant rqgtest Cases.

## Offline module staging (not public release)

`scripts/package_go_module.py --module <owned-module-path> --version <semver> --output <offline-proxy-dir>` stages the Go source under an explicit module identity in a local GOPROXY. This is independent of Python at Go runtime; staging requires Python. The native repository currently uses local-only `module rqgtest`, so an `example.com/rqgtest` test proxy is a **disposable conformance demonstration**, not an owned import path, published tag, or 0.2.8 release. The real canonical module owner must be fixed before the language publication gate.
