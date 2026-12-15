package rqgtest_test

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestGO04DuplicateCaseIDIsRejectedByOfficialAdapter(t *testing.T) {
	cmd := exec.Command("go", "test", "-count=1", "./testdata/adapter-invalid")
	result, err := cmd.CombinedOutput()
	if err == nil {
		t.Fatalf("duplicate IDs were silently accepted:\n%s", result)
	}
	if !strings.Contains(string(result), "duplicate Case ID") {
		t.Fatalf("wrong negative failure (wanted duplicate Case ID):\n%s", result)
	}
}

// A failing registration batch must never invoke an earlier production Case.
// Prove this with an actual filesystem side effect, not merely failure text.
func TestGO04AtomicRegistrationDoesNotExecuteProduction(t *testing.T) {
	sentinel := filepath.Join(t.TempDir(), "production-executed")
	cmd := exec.Command("go", "test", "-count=1", "-run", "^TestAtomicRegistration$", "./testdata/adapter-invalid")
	cmd.Env = append(os.Environ(), "RQGTEST_ATOMIC_SENTINEL="+sentinel)
	result, err := cmd.CombinedOutput()
	if err == nil || !strings.Contains(string(result), "duplicate Case ID") {
		t.Fatalf("expected registration rejection, got %v:\n%s", err, result)
	}
	if _, err := os.Stat(sentinel); err == nil || !os.IsNotExist(err) {
		t.Fatalf("production was executed (or sentinel cannot be inspected): %v", err)
	}
	if strings.Contains(string(result), "MUST_NOT_EXECUTE") {
		t.Fatalf("the earlier production Case unexpectedly ran:\n%s", result)
	}
}

func TestGO06ExplicitNoMatchFailsWithoutProduction(t *testing.T) {
	sentinel := filepath.Join(t.TempDir(), "production-executed")
	cmd := exec.Command("go", "test", "-count=1", "-run", "^TestNoMatchingCase$", "./testdata/adapter-invalid")
	cmd.Env = append(os.Environ(), "RQGTEST_ATOMIC_SENTINEL="+sentinel)
	output, err := cmd.CombinedOutput()
	if err == nil || !strings.Contains(string(output), "no matching Case") {
		t.Fatalf("no-match must fail explicitly, got %v:\n%s", err, output)
	}
	if _, err := os.Stat(sentinel); err == nil || !os.IsNotExist(err) {
		t.Fatalf("no-match executed production (or sentinel inspection failed): %v", err)
	}
}

func TestGO06MalformedUnselectedRegistrationAlsoBlocksExecution(t *testing.T) {
	sentinel := filepath.Join(t.TempDir(), "production-executed")
	cmd := exec.Command("go", "test", "-count=1", "-run", "^TestDuplicateOutsideSelection$", "./testdata/adapter-invalid")
	cmd.Env = append(os.Environ(), "RQGTEST_ATOMIC_SENTINEL="+sentinel)
	output, err := cmd.CombinedOutput()
	if err == nil || !strings.Contains(string(output), "duplicate Case ID") {
		t.Fatalf("malformed registration batch must fail, got %v:\n%s", err, output)
	}
	if _, err := os.Stat(sentinel); err == nil || !os.IsNotExist(err) {
		t.Fatalf("unselected duplicate allowed production execution: %v", err)
	}
}
