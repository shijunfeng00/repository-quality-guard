package rqgtest

// StatefulCase is the ordered, typed Case contract. S is the persistent
// receiver created exactly once by GetEntrypoint; I is a typed input payload.
// The unexported marker is provided only by the standard StatefulTestCase root.
type StatefulCase[S, I, O any] interface {
	statefulMarker()
	GetEntrypoint() func() S
	GetInputData() []StateStep[S, I, O]
	GetOutputData() []O
	Equals(expected O, actual O) bool
}

// StatefulTestCase is the standard root for ordered stateful tests.
type StatefulTestCase[S, I, O any] struct{}

func (StatefulTestCase[S, I, O]) statefulMarker() {}

// StateStep is a single ordered operation, with one independent oracle.
// Invoke receives the same receiver returned by the factory. Use a pointer S
// when the production API mutates receiver state across steps.
type StateStep[S, I, O any] struct {
	Invoke func(S, I) O
	Input  I
}

// RunStateful retains the original per-step ledger API.
func RunStateful[S, I, O any](c StatefulCase[S, I, O]) []SampleResult {
	return RunStatefulWithLimit(c, int(^uint(0)>>1)).Samples
}
