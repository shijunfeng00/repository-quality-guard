package rqgtest_test

import (
	"os/exec"
	"strings"
	"testing"
)

// These are genuine native Go compiler negatives. A diagnostic mismatch is
// not a pass: a missing toolchain or unrelated build failure cannot satisfy
// the oracle. Each negative is an independent source file.
func TestCaseCompilerContracts(t *testing.T) {
	for _, tt := range []struct{ file, diagnostic string }{
		{"main.go", "missing method Equals"},
		{"missing-state-equals.go", "missing method Equals"},
		{"wrong-state-entry.go", "wrong type for method GetEntrypoint"},
		{"wrong-normal-output.go", "wrong type for method GetOutputData"},
		{"missing-normal-root.go", "missing method caseMarker"},
	} {
		t.Run(tt.file, func(t *testing.T) {
			cmd := exec.Command("go", "build", "testdata/compilefail/"+tt.file)
			result, err := cmd.CombinedOutput()
			if err == nil || !strings.Contains(string(result), tt.diagnostic) {
				t.Fatalf("expected compiler rejection (%s), err=%v diagnostics=%s", tt.diagnostic, err, result)
			}
		})
	}
}
