package rqgtest_test

import (
	"errors"
	"fmt"
	"strings"
	"testing"

	rqgtest "rqgtest"
	"rqgtest/testdata/production"
)

func assertLedger(t *testing.T, b rqgtest.BatchResult, statuses ...string) {
	t.Helper()
	if len(b.Samples) != len(statuses) {
		t.Fatalf("sample loss: got %+v, want %v", b, statuses)
	}
	for i, s := range b.Samples {
		if s.Status != statuses[i] {
			t.Errorf("sample[%d]: %+v want %s", i, s, statuses[i])
		}
	}
	count := 0
	for _, s := range b.Samples {
		if s.Status == "PASS" {
			count++
		}
	}
	if b.Passed() != count {
		t.Errorf("passed count %d vs %d", b.Passed(), count)
	}
	if b.Succeeded() != (count > 0 && count == len(statuses) && b.Invalid == "") {
		t.Errorf("invalid succeeded=%t: %+v", b.Succeeded(), b)
	}
}

type PanicCase struct{ rqgtest.TestCase[int, int] }

func (PanicCase) GetEntrypoint() func(int) int {
	return func(n int) int {
		if n == 2 {
			panic("target-two")
		}
		return n
	}
}
func (PanicCase) GetInputData() []int  { return []int{1, 2, 3, 4} }
func (PanicCase) GetOutputData() []int { return []int{1, 2, 3, 4} }
func (PanicCase) Equals(expected, actual int) bool {
	if expected == 3 {
		panic("oracle-three")
	}
	return expected == actual
}

func TestGO03PanicNotSwallowedAndLaterSamplesKept(t *testing.T) {
	b := rqgtest.RunWithLimit[int, int](PanicCase{}, 10)
	assertLedger(t, b, "PASS", "FAIL", "INVALID", "PASS")
	if !strings.Contains(b.Samples[1].Detail, "production panic: string: target-two") {
		t.Error(b.Samples[1])
	}
	if !strings.Contains(b.Samples[2].Detail, "Oracle panic: string: oracle-three") {
		t.Error(b.Samples[2])
	}
	if len(rqgtest.Run[int, int](PanicCase{})) != 4 {
		t.Fatal("legacy Run must retain observations")
	}
}

type GoErrorCase struct{ rqgtest.TestCase[int, int] }

func (GoErrorCase) GetEntrypoint() func(int) (int, error) { return production.WithError }
func (GoErrorCase) GetInputData() []int                   { return []int{1, -1, -2, 2, 99, -3} }
func (GoErrorCase) GetOutputData() []rqgtest.Expected[int] {
	return []rqgtest.Expected[int]{
		{Kind: rqgtest.OutcomeReturn, Value: 2},
		{Kind: rqgtest.OutcomeError, Err: production.ErrNegative},
		{Kind: rqgtest.OutcomeReturn, Value: 3},
		{Kind: rqgtest.OutcomeError, Err: production.ErrNegative},
		{Kind: rqgtest.OutcomeError, Err: production.ErrNegative},
		{Kind: rqgtest.OutcomeError, Err: errors.New("a different sentinel")},
	}
}
func (GoErrorCase) Equals(expected, actual int) bool { return expected == actual }

var _ rqgtest.FallibleCase[int, int] = GoErrorCase{}

func TestGO03NativeErrorVersusPanic(t *testing.T) {
	b := rqgtest.RunFallible[int, int](GoErrorCase{}, 10)
	assertLedger(t, b, "PASS", "PASS", "FAIL", "FAIL", "FAIL", "FAIL")
	if !strings.Contains(b.Samples[2].Detail, "production error:") {
		t.Errorf("error misclassified %+v", b.Samples[2])
	}
	if !strings.Contains(b.Samples[3].Detail, "expected error, got return") {
		t.Errorf("missing err %+v", b.Samples[3])
	}
	if !strings.Contains(b.Samples[4].Detail, "production panic:") {
		t.Errorf("panic conflated with error %+v", b.Samples[4])
	}
	assertLedger(t, rqgtest.RunFallible[int, int](GoErrorCase{}, 2), "PASS", "PASS", "INVALID")
}

type BadOutcomeCase struct{ GoErrorCase }

// This intermediate root is intentionally not a legitimate rqgtest Case.
func TestGO03DirectRootAlwaysEnforced(t *testing.T) {
	assertLedger(t, rqgtest.RunFallible[int, int](BadOutcomeCase{}, 10), "INVALID")
}

type CounterPanicCase struct {
	rqgtest.StatefulTestCase[*production.FailureCounter, int, int]
}

func (CounterPanicCase) GetEntrypoint() func() *production.FailureCounter {
	return production.NewPlainFailureCounter
}
func (CounterPanicCase) GetInputData() []rqgtest.StateStep[*production.FailureCounter, int, int] {
	op := production.AddMaybePanic
	return []rqgtest.StateStep[*production.FailureCounter, int, int]{
		{Invoke: op, Input: 1}, {Invoke: op, Input: 99}, {Invoke: op, Input: 3}, {Invoke: op, Input: 4}, {Invoke: op, Input: 2},
	}
}
func (CounterPanicCase) GetOutputData() []int { return []int{1, 0, 4, 8, 10} }
func (CounterPanicCase) Equals(expected, actual int) bool {
	if expected == 8 {
		panic("state Oracle failed")
	}
	return expected == actual
}

func TestGO03StatefulPanicContinuationAndLimit(t *testing.T) {
	b := rqgtest.RunStatefulWithLimit[*production.FailureCounter, int, int](CounterPanicCase{}, 10)
	assertLedger(t, b, "PASS", "FAIL", "PASS", "INVALID", "PASS")
	if !strings.Contains(b.Samples[1].Detail, "production panic") {
		t.Error(b.Samples[1])
	}
	if !strings.Contains(b.Samples[3].Detail, "Oracle panic") {
		t.Error(b.Samples[3])
	}
	assertLedger(t, rqgtest.RunStatefulWithLimit[*production.FailureCounter, int, int](CounterPanicCase{}, 3), "PASS", "FAIL", "PASS", "INVALID")
}

type GoStatefulErrorCase struct {
	rqgtest.StatefulTestCase[*production.FailureCounter, int, int]
}

func (GoStatefulErrorCase) GetEntrypoint() func() (*production.FailureCounter, error) {
	return production.NewFailureCounter
}
func (GoStatefulErrorCase) GetInputData() []rqgtest.FallibleStateStep[*production.FailureCounter, int, int] {
	op := production.AddMaybeFail
	return []rqgtest.FallibleStateStep[*production.FailureCounter, int, int]{
		{Invoke: op, Input: 1}, {Invoke: op, Input: -1}, {Invoke: op, Input: 3}, {Invoke: op, Input: 99}, {Invoke: op, Input: 2},
	}
}
func (GoStatefulErrorCase) GetOutputData() []rqgtest.Expected[int] {
	return []rqgtest.Expected[int]{
		{Kind: rqgtest.OutcomeReturn, Value: 1},
		{Kind: rqgtest.OutcomeError, Err: production.ErrNegative},
		{Kind: rqgtest.OutcomeReturn, Value: 4},
		{Kind: rqgtest.OutcomeError, Err: production.ErrNegative},
		{Kind: rqgtest.OutcomeReturn, Value: 6},
	}
}
func (GoStatefulErrorCase) Equals(expected, actual int) bool { return expected == actual }

var _ rqgtest.FallibleStatefulCase[*production.FailureCounter, int, int] = GoStatefulErrorCase{}

func TestGO03StatefulErrorAndPanicDistinct(t *testing.T) {
	b := rqgtest.RunStatefulFallible[*production.FailureCounter, int, int](GoStatefulErrorCase{}, 20)
	assertLedger(t, b, "PASS", "PASS", "PASS", "FAIL", "PASS")
	if !strings.Contains(b.Samples[3].Detail, "production panic") {
		t.Error(b.Samples[3])
	}
}

type ScriptStream[T any] struct {
	values  []T
	index   int
	failAt  int
	panicAt int
}

func (s *ScriptStream[T]) Next() (v T, ok bool, err error) {
	if s.index == s.panicAt {
		panic("stream panic")
	}
	if s.index == s.failAt {
		return v, false, fmt.Errorf("stream rejected row %d", s.index)
	}
	if s.index >= len(s.values) {
		return v, false, nil
	}
	v = s.values[s.index]
	s.index++
	return v, true, nil
}

type TestStreamCase struct {
	rqgtest.TestCase[int, int]
	inputs, outputs                      []int
	badInput, badOracle, pInput, pOracle int
}

func (TestStreamCase) GetEntrypoint() func(int) int { return func(n int) int { return n } }
func (c TestStreamCase) GetInputData() rqgtest.Stream[int] {
	return &ScriptStream[int]{values: c.inputs, failAt: c.badInput, panicAt: c.pInput}
}
func (c TestStreamCase) GetOutputData() rqgtest.Stream[int] {
	return &ScriptStream[int]{values: c.outputs, failAt: c.badOracle, panicAt: c.pOracle}
}
func (TestStreamCase) Equals(expected, actual int) bool { return expected == actual }

var _ rqgtest.StreamCase[int, int] = TestStreamCase{}

func makeStream(inputs, outputs []int) TestStreamCase {
	return TestStreamCase{inputs: inputs, outputs: outputs, badInput: -1, badOracle: -1, pInput: -1, pOracle: -1}
}

func TestGO03StreamingPartialLedger(t *testing.T) {
	a := []int{1, 2, 3}
	b := []int{1, 2, 3}
	t.Run("success", func(t *testing.T) {
		assertLedger(t, rqgtest.RunStream[int, int](makeStream(a, b), 5), "PASS", "PASS", "PASS")
	})
	t.Run("input error", func(t *testing.T) {
		c := makeStream(a, b)
		c.badInput = 1
		result := rqgtest.RunStream[int, int](c, 5)
		assertLedger(t, result, "PASS", "INVALID")
		if !strings.Contains(result.Invalid, "input stream error") {
			t.Error(result)
		}
	})
	t.Run("oracle error", func(t *testing.T) {
		c := makeStream(a, b)
		c.badOracle = 1
		result := rqgtest.RunStream[int, int](c, 5)
		assertLedger(t, result, "PASS", "INVALID")
		if !strings.Contains(result.Invalid, "oracle stream error") {
			t.Error(result)
		}
	})
	t.Run("input panic", func(t *testing.T) {
		c := makeStream(a, b)
		c.pInput = 1
		result := rqgtest.RunStream[int, int](c, 5)
		assertLedger(t, result, "PASS", "INVALID")
		if !strings.Contains(result.Invalid, "input stream panic") {
			t.Error(result)
		}
	})
	t.Run("oracle panic", func(t *testing.T) {
		c := makeStream(a, b)
		c.pOracle = 1
		result := rqgtest.RunStream[int, int](c, 5)
		assertLedger(t, result, "PASS", "INVALID")
		if !strings.Contains(result.Invalid, "oracle stream panic") {
			t.Error(result)
		}
	})
	t.Run("limit", func(t *testing.T) {
		result := rqgtest.RunStream[int, int](makeStream(a, b), 2)
		assertLedger(t, result, "PASS", "PASS", "INVALID")
		if !strings.Contains(result.Invalid, "max_samples") {
			t.Error(result)
		}
	})
	t.Run("short oracle", func(t *testing.T) {
		assertLedger(t, rqgtest.RunStream[int, int](makeStream(a, b[:1]), 5), "PASS", "INVALID")
	})
	t.Run("empty", func(t *testing.T) { assertLedger(t, rqgtest.RunStream[int, int](makeStream(nil, nil), 5), "INVALID") })
	t.Run("invalid limit", func(t *testing.T) { assertLedger(t, rqgtest.RunStream[int, int](makeStream(a, b), 0), "INVALID") })
	t.Run("value mismatch", func(t *testing.T) {
		assertLedger(t, rqgtest.RunStream[int, int](makeStream(a, []int{1, 9, 3}), 5), "PASS", "FAIL", "PASS")
	})
}
