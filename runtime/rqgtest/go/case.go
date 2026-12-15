// Package rqgtest is an early native Go TestCase contract prototype.
// This package is not the completed Go SDK and has no Python or RQG dependency.
package rqgtest

import "reflect"

// Case is a type-safe behavior contract. An external Case embeds the standard
// TestCase root; the unexported marker is promoted from the embedded type.
type Case[I, O any] interface {
	caseMarker()
	GetEntrypoint() func(I) O
	GetInputData() []I
	GetOutputData() []O
	Equals(expected O, actual O) bool
}

// TestCase is the sole public normal-Case root for the Go prototype.
type TestCase[I, O any] struct{}

func (TestCase[I, O]) caseMarker() {}

type SampleResult struct {
	Status string
	Detail string
}

// Run retains the original slice-of-results API for GO-01/02 users.
// Native execution and panic handling are owned by RunWithLimit.
func Run[I, O any](c Case[I, O]) []SampleResult {
	return RunWithLimit(c, int(^uint(0)>>1)).Samples
}

// directRoot checks the *public Case declaration*, not production internals.
// Go interfaces alone cannot distinguish direct from transitive embedding.
// This is performed once per Case, never in the sample invocation loop.
func directRoot(caseValue any, root reflect.Type) bool {
	t := reflect.TypeOf(caseValue)
	if t == nil {
		return false
	}
	if t.Kind() == reflect.Pointer {
		t = t.Elem()
	}
	if t.Kind() != reflect.Struct {
		return false
	}
	for i := 0; i < t.NumField(); i++ {
		field := t.Field(i)
		if field.Anonymous && field.Type == root {
			return true
		}
	}
	return false
}
