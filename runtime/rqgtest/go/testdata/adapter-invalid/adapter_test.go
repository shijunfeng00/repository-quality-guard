package adapter_invalid

import (
	rqgtest "rqgtest"
	"testing"
)

type ExactCase struct{ rqgtest.TestCase[int, int] }

func (ExactCase) GetEntrypoint() func(int) int     { return func(n int) int { return n } }
func (ExactCase) GetInputData() []int              { return []int{1} }
func (ExactCase) GetOutputData() []int             { return []int{1} }
func (ExactCase) Equals(expected, actual int) bool { return expected == actual }

// This package is testdata and is only run explicitly as a negative fixture.
func TestDuplicateRegistration(t *testing.T) {
	rqgtest.Dispatch(t,
		rqgtest.Normal[int, int]("repeated", ExactCase{}, 10),
		rqgtest.Normal[int, int]("repeated", ExactCase{}, 10),
	)
}
