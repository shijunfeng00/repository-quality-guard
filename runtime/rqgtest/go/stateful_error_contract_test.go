package rqgtest_test

import (
	"errors"
	rqgtest "rqgtest"
	"strings"
	"testing"
)

type brokenErrorFormatter struct{}

func (brokenErrorFormatter) Error() string { panic("broken error formatter") }

type failingFactoryCase struct {
	rqgtest.StatefulTestCase[*int, int, int]
	panicFormatting bool
}

func (c failingFactoryCase) GetEntrypoint() func() (*int, error) {
	return func() (*int, error) {
		if c.panicFormatting {
			return nil, brokenErrorFormatter{}
		}
		return nil, errors.New("factory refused initialization")
	}
}
func (failingFactoryCase) GetInputData() []rqgtest.FallibleStateStep[*int, int, int] {
	return []rqgtest.FallibleStateStep[*int, int, int]{{
		Invoke: func(counter *int, increment int) (int, error) { *counter += increment; return *counter, nil },
		Input:  1,
	}}
}
func (failingFactoryCase) GetOutputData() []rqgtest.Expected[int] {
	return []rqgtest.Expected[int]{{Kind: rqgtest.OutcomeReturn, Value: 1}}
}
func (failingFactoryCase) Equals(expected, actual int) bool { return expected == actual }

func TestStatefulFactoryErrorFormattingNeverEscapesExecutor(t *testing.T) {
	for _, scenario := range []struct {
		broken         bool
		status, detail string
	}{
		{false, "FAIL", "factory refused initialization"},
		{true, "INVALID", "initialization error formatting panic"},
	} {
		result := rqgtest.RunStatefulFallible[*int, int, int](failingFactoryCase{panicFormatting: scenario.broken}, 2)
		if len(result.Samples) != 1 || result.Samples[0].Status != scenario.status || !strings.Contains(result.Samples[0].Detail, scenario.detail) || result.Succeeded() {
			t.Fatalf("invalid factory observation: %+v", result)
		}
	}
}
