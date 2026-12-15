package rqgtest

import (
	"fmt"
	"reflect"
)

// RunStatefulWithLimit uses exactly one real production receiver, executing
// every transition in order. A failing step does not erase other observations.
func RunStatefulWithLimit[S, I, O any](c StatefulCase[S, I, O], maxSamples int) BatchResult {
	if maxSamples < 1 {
		return invalidBatch("max_samples must be positive", nil)
	}
	if msg := validateRoot(c, reflect.TypeOf(StatefulTestCase[S, I, O]{})); msg != "" {
		return invalidBatch(msg, nil)
	}
	steps, pan := guarded(c.GetInputData)
	if pan != "" {
		return invalidBatch("input source panic: "+pan, nil)
	}
	expect, pan := guarded(c.GetOutputData)
	if pan != "" {
		return invalidBatch("oracle source panic: "+pan, nil)
	}
	if len(steps) == 0 || len(steps) != len(expect) {
		return invalidBatch("nonempty aligned steps/expected required", nil)
	}
	factory, pan := guarded(c.GetEntrypoint)
	if pan != "" {
		return invalidBatch("entrypoint lookup panic: "+pan, nil)
	}
	if factory == nil {
		return invalidBatch("nil production factory", nil)
	}
	for _, step := range steps {
		if step.Invoke == nil {
			return invalidBatch("nil production operation", nil)
		}
	}
	receiver, pan := guarded(factory)
	if pan != "" {
		return BatchResult{Samples: []SampleResult{{Status: "FAIL", Detail: "initialization panic: " + pan}}}
	}
	out := make([]SampleResult, 0, min(len(steps), maxSamples)+1)
	for i, step := range steps {
		if i >= maxSamples {
			return invalidBatch(fmt.Sprintf("max_samples exceeded (limit=%d)", maxSamples), out)
		}
		outcome := invokeOrdinary(func(input I) O { return step.Invoke(receiver, input) }, c.Equals, expect[i], step.Input)
		out = append(out, outcome)
	}
	return BatchResult{Samples: out}
}

// FallibleStatefulCase keeps the standard stateful root while exposing native
// (value,error) returns. The factory itself may also return an error.
type FallibleStateStep[S, I, O any] struct {
	Invoke func(S, I) (O, error)
	Input  I
}
type FallibleStatefulCase[S, I, O any] interface {
	statefulMarker()
	GetEntrypoint() func() (S, error)
	GetInputData() []FallibleStateStep[S, I, O]
	GetOutputData() []Expected[O]
	Equals(expected, actual O) bool
}

func RunStatefulFallible[S, I, O any](c FallibleStatefulCase[S, I, O], maxSamples int) BatchResult {
	if maxSamples < 1 {
		return invalidBatch("max_samples must be positive", nil)
	}
	if msg := validateRoot(c, reflect.TypeOf(StatefulTestCase[S, I, O]{})); msg != "" {
		return invalidBatch(msg, nil)
	}
	steps, pan := guarded(c.GetInputData)
	if pan != "" {
		return invalidBatch("input source panic: "+pan, nil)
	}
	expected, pan := guarded(c.GetOutputData)
	if pan != "" {
		return invalidBatch("oracle source panic: "+pan, nil)
	}
	if len(steps) == 0 || len(steps) != len(expected) {
		return invalidBatch("nonempty aligned steps/expected required", nil)
	}
	factory, pan := guarded(c.GetEntrypoint)
	if pan != "" {
		return invalidBatch("entrypoint lookup panic: "+pan, nil)
	}
	if factory == nil {
		return invalidBatch("nil production factory", nil)
	}
	for _, step := range steps {
		if step.Invoke == nil {
			return invalidBatch("nil production operation", nil)
		}
	}
	type creation struct {
		receiver S
		err      error
	}
	created, pan := guarded(func() creation { receiver, err := factory(); return creation{receiver, err} })
	if pan != "" {
		return BatchResult{Samples: []SampleResult{{Status: "FAIL", Detail: "initialization panic: " + pan}}}
	}
	if created.err != nil {
		detail, formattingPanic := guarded(created.err.Error)
		if formattingPanic != "" {
			return invalidBatch("initialization error formatting panic: "+formattingPanic, nil)
		}
		return BatchResult{Samples: []SampleResult{{Status: "FAIL", Detail: "initialization error: " + detail}}}
	}
	out := make([]SampleResult, 0, min(len(steps), maxSamples)+1)
	for i, step := range steps {
		if i >= maxSamples {
			return invalidBatch(fmt.Sprintf("max_samples exceeded (limit=%d)", maxSamples), out)
		}
		e := expected[i]
		if e.Kind != OutcomeReturn && e.Kind != OutcomeError {
			out = append(out, SampleResult{Status: "INVALID", Detail: "unsupported expected outcome"})
			continue
		}
		if e.Kind == OutcomeError && e.Err == nil {
			out = append(out, SampleResult{Status: "INVALID", Detail: "expected error must be non-nil"})
			continue
		}
		type response struct {
			value O
			err   error
		}
		actual, p := guarded(func() response { v, err := step.Invoke(created.receiver, step.Input); return response{v, err} })
		if p != "" {
			out = append(out, SampleResult{Status: "FAIL", Detail: "production panic: " + p})
			continue
		}
		out = append(out, compareFallible(e, actual.value, actual.err, c.Equals))
	}
	return BatchResult{Samples: out}
}
