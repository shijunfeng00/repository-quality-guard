package rqgtest

import (
	"fmt"
	"strings"
	"testing"
)

// RegisteredCase can only be implemented by this SDK. A native TestXxx
// invokes Dispatch; users still must supply the standard rqgtest Case root
// and cannot substitute an arbitrary testing.T callback for a Case.
type RegisteredCase interface {
	registeredCase()
	caseID() string
	execute() BatchResult
}

type registered struct {
	name string
	run  func() BatchResult
}

func (registered) registeredCase()        {}
func (r registered) caseID() string       { return r.name }
func (r registered) execute() BatchResult { return r.run() }

func Normal[I, O any](name string, c Case[I, O], limit int) RegisteredCase {
	return registered{name, func() BatchResult { return RunWithLimit(c, limit) }}
}
func Stateful[S, I, O any](name string, c StatefulCase[S, I, O], limit int) RegisteredCase {
	return registered{name, func() BatchResult { return RunStatefulWithLimit(c, limit) }}
}
func Fallible[I, O any](name string, c FallibleCase[I, O], limit int) RegisteredCase {
	return registered{name, func() BatchResult { return RunFallible(c, limit) }}
}
func Streamed[I, O any](name string, c StreamCase[I, O], limit int) RegisteredCase {
	return registered{name, func() BatchResult { return RunStream(c, limit) }}
}
func StatefulFallible[S, I, O any](name string, c FallibleStatefulCase[S, I, O], limit int) RegisteredCase {
	return registered{name, func() BatchResult { return RunStatefulFallible(c, limit) }}
}

// Dispatch delegates *only* scheduling and result display to Go testing.
// The native -run filter automatically selects matching subtest IDs. A
// distinct canonical ID is required; no Case execution occurs during lookup.
// Dispatch first validates the entire registration batch. Invalid later entries
// must not execute earlier production Cases as a partial side effect.
func validateRegistrationBatch(t *testing.T, cases []RegisteredCase) bool {
	t.Helper()
	if len(cases) == 0 {
		t.Error("rqgtest: no Cases registered")
		return false
	}
	seen := make(map[string]struct{}, len(cases))
	valid := true
	for _, c := range cases {
		if c == nil {
			t.Error("rqgtest: nil registration")
			valid = false
			continue
		}
		id := c.caseID()
		if id == "" || strings.ContainsAny(id, "/ \t\r\n") {
			t.Errorf("rqgtest: invalid Case ID %q (use nonempty single subtest segment)", id)
			valid = false
			continue
		}
		if _, exists := seen[id]; exists {
			t.Errorf("rqgtest: duplicate Case ID %q", id)
			valid = false
			continue
		}
		seen[id] = struct{}{}
	}
	return valid
}

// Dispatch schedules all registered rqgtest Cases through native subtests.
func Dispatch(t *testing.T, cases ...RegisteredCase) {
	t.Helper()
	if !validateRegistrationBatch(t, cases) {
		return
	}
	for _, c := range cases {
		id := c.caseID()
		t.Run(id, func(t *testing.T) {
			report := c.execute()
			if !report.Succeeded() {
				t.Errorf("rqgtest Case %q: %d/%d passed, invalid=%q, ledger=%s",
					id, report.Passed(), len(report.Samples), report.Invalid, formatLedger(report.Samples))
			}
		})
	}
}

// DispatchExact runs exactly one explicitly named Case. Unlike the native
// go test -run filter (which exits zero on no matches), this method rejects a
// missing Case with a failing result. It validates the *entire* registration
// batch before the first production call, including duplicates outside the
// chosen name. No user-provided callback may replace a standard Case root.
func DispatchExact(t *testing.T, selected string, cases ...RegisteredCase) {
	t.Helper()
	if !validateRegistrationBatch(t, cases) {
		return
	}
	for _, c := range cases {
		if c.caseID() == selected {
			Dispatch(t, c)
			return
		}
	}
	t.Errorf("rqgtest: no matching Case %q", selected)
}

func formatLedger(samples []SampleResult) string {
	if len(samples) == 0 {
		return "[]"
	}
	var parts []string
	for i, s := range samples {
		parts = append(parts, fmt.Sprintf("%d:%s(%s)", i+1, s.Status, s.Detail))
	}
	return "[" + strings.Join(parts, ", ") + "]"
}
