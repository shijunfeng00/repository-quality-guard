package rqgtest

import (
	"errors"
	"fmt"
	"reflect"
)

// BatchResult retains all observations, even when a later stream fails.
// Empty or invalid executions are never successful.
type BatchResult struct {
	Samples []SampleResult
	Invalid string
}

func (b BatchResult) Passed() int {
	n := 0
	for _, s := range b.Samples {
		if s.Status == "PASS" {
			n++
		}
	}
	return n
}
func (b BatchResult) Succeeded() bool {
	if b.Invalid != "" || len(b.Samples) == 0 {
		return false
	}
	for _, s := range b.Samples {
		if s.Status != "PASS" {
			return false
		}
	}
	return true
}

// guarded distinguishes a panic in user/production code from a returned error.
// It is applied around each invocation rather than around the complete Case,
// so previous and subsequent observations remain available.
func guarded[T any](f func() T) (value T, panicText string) {
	defer func() {
		if r := recover(); r != nil {
			panicText = fmt.Sprintf("%T: %v", r, r)
		}
	}()
	value = f()
	return
}

func invalidBatch(reason string, previous []SampleResult) BatchResult {
	copied := append([]SampleResult(nil), previous...)
	copied = append(copied, SampleResult{Status: "INVALID", Detail: reason})
	return BatchResult{Samples: copied, Invalid: reason}
}

func validateRoot(c any, root reflect.Type) string {
	if v := reflect.ValueOf(c); v.IsValid() && v.Kind() == reflect.Pointer && v.IsNil() {
		return "nil Case"
	}
	if !directRoot(c, root) {
		return "Case must directly embed standard TestCase root"
	}
	return ""
}

// RunWithLimit executes the ordinary four-method Case contract. The limit
// counts invocations, not the expected-data rows. It never drops prior results.
func RunWithLimit[I, O any](c Case[I, O], maxSamples int) BatchResult {
	if maxSamples < 1 {
		return invalidBatch("max_samples must be positive", nil)
	}
	if msg := validateRoot(c, reflect.TypeOf(TestCase[I, O]{})); msg != "" {
		return invalidBatch(msg, nil)
	}
	inputs, pan := guarded(c.GetInputData)
	if pan != "" {
		return invalidBatch("input source panic: "+pan, nil)
	}
	expected, pan := guarded(c.GetOutputData)
	if pan != "" {
		return invalidBatch("oracle source panic: "+pan, nil)
	}
	if len(inputs) == 0 || len(inputs) != len(expected) {
		return invalidBatch("nonempty aligned inputs/expected required", nil)
	}
	entry, pan := guarded(c.GetEntrypoint)
	if pan != "" {
		return invalidBatch("entrypoint lookup panic: "+pan, nil)
	}
	if entry == nil {
		return invalidBatch("nil production entrypoint", nil)
	}
	out := make([]SampleResult, 0, min(len(inputs), maxSamples)+1)
	for i, input := range inputs {
		if i >= maxSamples {
			return invalidBatch(fmt.Sprintf("max_samples exceeded (limit=%d)", maxSamples), out)
		}
		out = append(out, invokeOrdinary(entry, c.Equals, expected[i], input))
	}
	return BatchResult{Samples: out}
}

func invokeOrdinary[I, O any](entry func(I) O, eq func(O, O) bool, expected O, input I) SampleResult {
	actual, pan := guarded(func() O { return entry(input) })
	if pan != "" {
		return SampleResult{Status: "FAIL", Detail: "production panic: " + pan}
	}
	matches, pan := guarded(func() bool { return eq(expected, actual) })
	if pan != "" {
		return SampleResult{Status: "INVALID", Detail: "Oracle panic: " + pan}
	}
	if matches {
		return SampleResult{Status: "PASS"}
	}
	return SampleResult{Status: "FAIL", Detail: "Oracle mismatch"}
}

// OutcomeKind identifies a native Go return versus a returned error. Panics are
// exceptional runtime observations and never silently treated as error values.
type OutcomeKind string

const (
	OutcomeReturn OutcomeKind = "RETURN"
	OutcomeError  OutcomeKind = "ERROR"
)

type Expected[O any] struct {
	Kind  OutcomeKind
	Value O
	Err   error
}

// FallibleCase retains four typed methods and the same mandatory TestCase root.
// Unlike an ordinary Case, its production function returns (O,error) directly.
type FallibleCase[I, O any] interface {
	caseMarker()
	GetEntrypoint() func(I) (O, error)
	GetInputData() []I
	GetOutputData() []Expected[O]
	Equals(expected, actual O) bool
}

func RunFallible[I, O any](c FallibleCase[I, O], maxSamples int) BatchResult {
	if maxSamples < 1 {
		return invalidBatch("max_samples must be positive", nil)
	}
	if msg := validateRoot(c, reflect.TypeOf(TestCase[I, O]{})); msg != "" {
		return invalidBatch(msg, nil)
	}
	inputs, pan := guarded(c.GetInputData)
	if pan != "" {
		return invalidBatch("input source panic: "+pan, nil)
	}
	expect, pan := guarded(c.GetOutputData)
	if pan != "" {
		return invalidBatch("oracle source panic: "+pan, nil)
	}
	if len(inputs) == 0 || len(inputs) != len(expect) {
		return invalidBatch("nonempty aligned inputs/expected required", nil)
	}
	entry, pan := guarded(c.GetEntrypoint)
	if pan != "" {
		return invalidBatch("entrypoint lookup panic: "+pan, nil)
	}
	if entry == nil {
		return invalidBatch("nil production entrypoint", nil)
	}
	out := make([]SampleResult, 0, min(len(inputs), maxSamples)+1)
	for i, input := range inputs {
		if i >= maxSamples {
			return invalidBatch(fmt.Sprintf("max_samples exceeded (limit=%d)", maxSamples), out)
		}
		e := expect[i]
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
		observed, panicText := guarded(func() response { v, err := entry(input); return response{v, err} })
		if panicText != "" {
			out = append(out, SampleResult{Status: "FAIL", Detail: "production panic: " + panicText})
			continue
		}
		out = append(out, compareFallible(e, observed.value, observed.err, c.Equals))
	}
	return BatchResult{Samples: out}
}

// Stream is an explicit native source. ok=false means EOF, err!=nil means
// source failure. It never requires serialization or Python's iterator model.
type Stream[T any] interface {
	Next() (value T, ok bool, err error)
}
type StreamCase[I, O any] interface {
	caseMarker()
	GetEntrypoint() func(I) O
	GetInputData() Stream[I]
	GetOutputData() Stream[O]
	Equals(expected, actual O) bool
}

// RunStream preserves an ordered partial ledger if a native stream fails,
// is mismatched, or exceeds maxSamples; no unbounded Case can silently PASS.
func RunStream[I, O any](c StreamCase[I, O], maxSamples int) BatchResult {
	if maxSamples < 1 {
		return invalidBatch("max_samples must be positive", nil)
	}
	if msg := validateRoot(c, reflect.TypeOf(TestCase[I, O]{})); msg != "" {
		return invalidBatch(msg, nil)
	}
	in, pan := guarded(c.GetInputData)
	if pan != "" {
		return invalidBatch("input source panic: "+pan, nil)
	}
	oracle, pan := guarded(c.GetOutputData)
	if pan != "" {
		return invalidBatch("oracle source panic: "+pan, nil)
	}
	if in == nil || oracle == nil {
		return invalidBatch("nil input/oracle stream", nil)
	}
	entry, pan := guarded(c.GetEntrypoint)
	if pan != "" {
		return invalidBatch("entrypoint lookup panic: "+pan, nil)
	}
	if entry == nil {
		return invalidBatch("nil production entrypoint", nil)
	}
	out := make([]SampleResult, 0, min(maxSamples, 16))
	for i := 0; ; i++ {
		type value[T any] struct {
			v   T
			ok  bool
			err error
		}
		input, ip := guarded(func() value[I] { v, ok, err := in.Next(); return value[I]{v, ok, err} })
		if ip != "" {
			return invalidBatch("input stream panic: "+ip, out)
		}
		if input.err != nil {
			return invalidBatch("input stream error: "+input.err.Error(), out)
		}
		exp, ep := guarded(func() value[O] { v, ok, err := oracle.Next(); return value[O]{v, ok, err} })
		if ep != "" {
			return invalidBatch("oracle stream panic: "+ep, out)
		}
		if exp.err != nil {
			return invalidBatch("oracle stream error: "+exp.err.Error(), out)
		}
		if !input.ok && !exp.ok {
			if len(out) == 0 {
				return invalidBatch("empty input/output stream", nil)
			}
			return BatchResult{Samples: out}
		}
		if input.ok != exp.ok {
			return invalidBatch("input/output stream lengths differ", out)
		}
		if i >= maxSamples {
			return invalidBatch(fmt.Sprintf("max_samples exceeded (limit=%d)", maxSamples), out)
		}
		out = append(out, invokeOrdinary(entry, c.Equals, exp.v, input.v))
	}
}

// compareFallible is the single owner of native Go (value,error) outcomes.
// Error is a returned value, not a panic. Errors.Is may itself execute custom
// error code, so both it and Error() are guarded like an Oracle.
func compareFallible[O any](expected Expected[O], actual O, actualErr error, equals func(O, O) bool) SampleResult {
	if actualErr != nil {
		if expected.Kind == OutcomeError {
			match, pan := guarded(func() bool { return errors.Is(actualErr, expected.Err) })
			if pan != "" {
				return SampleResult{Status: "INVALID", Detail: "error Oracle panic: " + pan}
			}
			if match {
				return SampleResult{Status: "PASS"}
			}
		}
		detail, pan := guarded(actualErr.Error)
		if pan != "" {
			return SampleResult{Status: "INVALID", Detail: "error formatting panic: " + pan}
		}
		return SampleResult{Status: "FAIL", Detail: "production error: " + detail}
	}
	if expected.Kind == OutcomeError {
		return SampleResult{Status: "FAIL", Detail: "expected error, got return"}
	}
	match, pan := guarded(func() bool { return equals(expected.Value, actual) })
	if pan != "" {
		return SampleResult{Status: "INVALID", Detail: "Oracle panic: " + pan}
	}
	if match {
		return SampleResult{Status: "PASS"}
	}
	return SampleResult{Status: "FAIL", Detail: "Oracle mismatch"}
}
