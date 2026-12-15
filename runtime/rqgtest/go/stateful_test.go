package rqgtest_test

import (
	rqgtest "rqgtest"
	"rqgtest/testdata/production"
	"testing"
)

type CounterCase struct {
	rqgtest.StatefulTestCase[*production.Counter, int, int]
	broken     bool
	refactored bool
}

func (CounterCase) GetEntrypoint() func() *production.Counter { return production.NewCounter }
func (c CounterCase) GetInputData() []rqgtest.StateStep[*production.Counter, int, int] {
	op := production.AddToCounter
	if c.broken {
		op = production.BrokenCounterAdd
	}
	if c.refactored {
		op = production.RefactoredCounterAdd
	}
	return []rqgtest.StateStep[*production.Counter, int, int]{
		{Invoke: op, Input: 3}, {Invoke: op, Input: 4}, {Invoke: op, Input: -2},
	}
}
func (CounterCase) GetOutputData() []int             { return []int{3, 7, 5} }
func (CounterCase) Equals(expected, actual int) bool { return expected == actual }

var _ rqgtest.StatefulCase[*production.Counter, int, int] = CounterCase{}

func TestStatefulNativeCase(t *testing.T) {
	for _, tt := range []struct {
		name               string
		broken, refactored bool
		want               string
	}{
		{"correct", false, false, "PASS"}, {"broken", true, false, "FAIL"},
		{"private-refactor", false, true, "PASS"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			results := rqgtest.RunStateful[*production.Counter, int, int](CounterCase{broken: tt.broken, refactored: tt.refactored})
			if len(results) != 3 {
				t.Fatalf("lost steps %+v", results)
			}
			// Observations [3,7,5] are impossible if the receiver is rebuilt on
			// every operation; no inspection of private Counter fields is needed.
			for i, r := range results {
				if r.Status != tt.want {
					t.Fatalf("step %d: want %s got %+v", i, tt.want, results)
				}
			}
		})
	}
}

type BadStepCase struct {
	rqgtest.StatefulTestCase[*production.Counter, int, int]
}

func (BadStepCase) GetEntrypoint() func() *production.Counter { return production.NewCounter }
func (BadStepCase) GetInputData() []rqgtest.StateStep[*production.Counter, int, int] {
	return []rqgtest.StateStep[*production.Counter, int, int]{{}}
}
func (BadStepCase) GetOutputData() []int             { return []int{3} }
func (BadStepCase) Equals(expected, actual int) bool { return expected == actual }
func TestStatefulInvalidInputs(t *testing.T) {
	results := rqgtest.RunStateful[*production.Counter, int, int](BadStepCase{})
	if len(results) != 1 || results[0].Status != "INVALID" {
		t.Fatalf("invalid op accepted: %+v", results)
	}
}

type indirectStateCase struct{ CounterCase }

func TestIndirectStatefulRootRejected(t *testing.T) {
	results := rqgtest.RunStateful[*production.Counter, int, int](indirectStateCase{CounterCase{}})
	if len(results) != 1 || results[0].Status != "INVALID" {
		t.Fatalf("indirect root accepted: %+v", results)
	}
}
