package rqgtest_test

import (
	rqgtest "rqgtest"
	"rqgtest/testdata/production"
	"testing"
)

// This is the only Go testing entrypoint; actual production invocation and
// Oracle execution remain owned by rqgtest's four-method Case abstraction.
func TestRQGTestCases(t *testing.T) {
	rqgtest.Dispatch(t,
		rqgtest.Normal[[2]int, int]("normal_add", AddCase{}, 10),
		rqgtest.Stateful[*production.Counter, int, int]("stateful_counter", CounterCase{}, 10),
	)
}
