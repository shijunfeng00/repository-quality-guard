package adapter_invalid

import (
	"os"
	rqgtest "rqgtest"
	"testing"
)

// GO-04 negative fixture: the last duplicate must prevent every Case from running.
// If Dispatch executes the first Case, that Case produces a marker FAIL, which
// must never appear in the native go test output.
type MustNotRun struct{ rqgtest.TestCase[int, int] }

func (MustNotRun) GetEntrypoint() func(int) int {
	return func(int) int {
		if p := os.Getenv("RQGTEST_ATOMIC_SENTINEL"); p != "" {
			_ = os.WriteFile(p, []byte("executed"), 0600)
		}
		panic("MUST_NOT_EXECUTE")
	}
}
func (MustNotRun) GetInputData() []int  { return []int{1} }
func (MustNotRun) GetOutputData() []int { return []int{1} }
func (MustNotRun) Equals(a, b int) bool { return a == b }
func TestAtomicRegistration(t *testing.T) {
	rqgtest.Dispatch(t,
		rqgtest.Normal[int, int]("first", MustNotRun{}, 1),
		rqgtest.Normal[int, int]("first", MustNotRun{}, 1),
	)
}

// Explicit selection must fail without touching production when no ID matches.
func TestNoMatchingCase(t *testing.T) {
	rqgtest.DispatchExact(t, "absent", rqgtest.Normal[int, int]("present", MustNotRun{}, 1))
}

// Even a duplicate outside the selected ID is a malformed registration batch.
func TestDuplicateOutsideSelection(t *testing.T) {
	rqgtest.DispatchExact(t, "first",
		rqgtest.Normal[int, int]("first", MustNotRun{}, 1),
		rqgtest.Normal[int, int]("duplicate", MustNotRun{}, 1),
		rqgtest.Normal[int, int]("duplicate", MustNotRun{}, 1))
}
