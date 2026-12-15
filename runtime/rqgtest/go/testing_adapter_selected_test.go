package rqgtest_test

import (
	rqgtest "rqgtest"
	"rqgtest/testdata/production"
	"testing"
)

// Explicit exact selection must run the chosen Case and skip stateful work.
func TestGO06ExplicitExactSelection(t *testing.T) {
	rqgtest.DispatchExact(t, "normal_add",
		rqgtest.Normal[[2]int, int]("normal_add", AddCase{}, 10),
		rqgtest.Stateful[*production.Counter, int, int]("stateful_counter", CounterCase{}, 10))
}
