package rqgtest_test

import (
	rqgtest "rqgtest"
	"rqgtest/testdata/production"
	"testing"
)

type AddCase struct {
	rqgtest.TestCase[[2]int, int]
	broken     bool
	refactored bool
}

func (c AddCase) GetEntrypoint() func([2]int) int {
	if c.broken {
		return production.BrokenAdd
	}
	if c.refactored {
		return production.RefactoredAdd
	}
	return production.Add
}
func (AddCase) GetInputData() [][2]int           { return [][2]int{{2, 3}, {-2, 1}} }
func (AddCase) GetOutputData() []int             { return []int{5, -1} }
func (AddCase) Equals(expected, actual int) bool { return expected == actual }

var _ rqgtest.Case[[2]int, int] = AddCase{}

func TestNativeCaseBehavior(t *testing.T) {
	for _, tt := range []struct {
		name               string
		broken, refactored bool
		want               string
	}{
		{"correct", false, false, "PASS"},
		{"wrong-behavior", true, false, "FAIL"},
		{"private-refactor", false, true, "PASS"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			results := rqgtest.Run[[2]int, int](AddCase{broken: tt.broken, refactored: tt.refactored})
			if len(results) != 2 {
				t.Fatalf("lost samples: %+v", results)
			}
			for _, r := range results {
				if r.Status != tt.want {
					t.Fatalf("want %s got %+v", tt.want, results)
				}
			}
		})
	}
}

type nestedAddCase struct{ AddCase }

func TestIndirectNormalRootRejected(t *testing.T) {
	c := nestedAddCase{AddCase{}}
	results := rqgtest.Run[[2]int, int](c)
	if len(results) != 1 || results[0].Status != "INVALID" {
		t.Fatalf("indirect root accepted: %+v", results)
	}
}
