package rqgtest_test

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"testing"
)

// TestNativeExporterObservesProduction exercises an external four-method Case,
// not a fabricated BatchResult. Its production target is a separate package.
func TestNativeExporterObservesProduction(t *testing.T) {
	source := filepath.Join("testdata", "production", "arithmetic.go")
	sourceBytes, err := os.ReadFile(source)
	if err != nil {
		t.Fatal(err)
	}
	digest := sha256.Sum256(sourceBytes)
	expectedHash := hex.EncodeToString(digest[:])
	for _, scenario := range []struct {
		name      string
		statuses  []string
		succeeded bool
	}{
		{"PASS", []string{"PASS"}, true},
		{"FAIL", []string{"PASS", "FAIL"}, false},
		{"INVALID", []string{"PASS", "INVALID"}, false},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			reportPath := filepath.Join(t.TempDir(), "report.json")
			cmd := exec.Command("go", "run", "./testdata/exporter", scenario.name, source, reportPath)
			output, err := cmd.CombinedOutput()
			if err != nil {
				t.Fatalf("native Case failed: %v: %s", err, output)
			}
			raw, err := os.ReadFile(reportPath)
			if err != nil {
				t.Fatal(err)
			}
			var result struct {
				ProtocolVersion string            `json:"protocol_version"`
				Language        string            `json:"language"`
				Succeeded       bool              `json:"succeeded"`
				CaseSHA256      map[string]string `json:"case_sha256"`
				Samples         []struct {
					Status string `json:"status"`
				} `json:"samples"`
			}
			if err := json.Unmarshal(raw, &result); err != nil {
				t.Fatal(err)
			}
			statuses := make([]string, len(result.Samples))
			for i, sample := range result.Samples {
				statuses[i] = sample.Status
			}
			if !reflect.DeepEqual(statuses, scenario.statuses) || result.Succeeded != scenario.succeeded {
				t.Fatalf("observed wrong behavior: %v, succeeded=%t", statuses, result.Succeeded)
			}
			if result.ProtocolVersion != "rqgtest/result/v1" || result.Language != "go" || result.CaseSHA256[source] != expectedHash {
				t.Fatalf("untrue report identity: %+v", result)
			}
		})
	}
}
