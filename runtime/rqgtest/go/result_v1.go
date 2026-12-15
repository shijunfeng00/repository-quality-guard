package rqgtest

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"runtime"
	"strings"
)

// ResultV1 is the portable projection of an already executed native BatchResult.
// It never serializes inputs, target objects or Oracle implementations.
type ResultV1 struct {
	ProtocolVersion string            `json:"protocol_version"`
	Executor        string            `json:"executor"`
	Language        string            `json:"language"`
	Target          string            `json:"target"`
	Environment     ResultEnvironment `json:"environment"`
	Passed          int               `json:"passed"`
	Total           int               `json:"total"`
	Succeeded       bool              `json:"succeeded"`
	Invalid         *string           `json:"invalid"`
	Samples         []ResultSample    `json:"samples"`
	CaseSHA256      map[string]string `json:"case_sha256"`
}
type ResultEnvironment struct {
	Runtime  string `json:"runtime"`
	Platform string `json:"platform"`
	Compiler string `json:"compiler"`
}
type ResultSample struct {
	Name   string `json:"name"`
	Status string `json:"status"`
	Detail string `json:"detail"`
}

// SourceSHA256 binds a report to actual on-disk bytes, not a supplied fake hash.
func SourceSHA256(filename string) (string, error) {
	if filename == "" {
		return "", fmt.Errorf("empty source filename")
	}
	b, err := os.ReadFile(filename)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:]), nil
}

// ToResultV1 constructs a validated protocol-v1 report. A source path MUST be
// supplied; a test cannot claim a source identity without reading real bytes.
func ToResultV1(b BatchResult, caseID, target string, sourceFiles ...string) (ResultV1, error) {
	var zero ResultV1
	if strings.TrimSpace(caseID) == "" || strings.TrimSpace(target) == "" {
		return zero, fmt.Errorf("nonempty Case ID and target required")
	}
	if len(sourceFiles) == 0 {
		return zero, fmt.Errorf("at least one real source required")
	}
	hashes := make(map[string]string, len(sourceFiles))
	for _, filename := range sourceFiles {
		if filename == "" {
			return zero, fmt.Errorf("empty source file")
		}
		if _, exists := hashes[filename]; exists {
			return zero, fmt.Errorf("duplicate source file %q", filename)
		}
		hash, err := SourceSHA256(filename)
		if err != nil {
			return zero, fmt.Errorf("source %q: %w", filename, err)
		}
		hashes[filename] = hash
	}
	rows := make([]ResultSample, len(b.Samples))
	passed := 0
	for i, s := range b.Samples {
		switch s.Status {
		case "PASS":
			passed++
		case "FAIL", "INVALID":
		default:
			return zero, fmt.Errorf("unrecognized native sample status %q", s.Status)
		}
		rows[i] = ResultSample{Name: fmt.Sprintf("%s[%d]", caseID, i+1), Status: s.Status, Detail: s.Detail}
	}
	if len(rows) == 0 || b.Passed() != passed || b.Succeeded() != (len(rows) > 0 && passed == len(rows) && b.Invalid == "") {
		return zero, fmt.Errorf("native batch counts inconsistent")
	}
	var invalid *string
	if b.Invalid != "" {
		msg := b.Invalid
		invalid = &msg
	}
	return ResultV1{
		ProtocolVersion: "rqgtest/result/v1", Executor: "rqgtest/go", Language: "go", Target: target,
		Environment: ResultEnvironment{Runtime: runtime.Version(), Platform: runtime.GOOS + "/" + runtime.GOARCH, Compiler: runtime.Compiler},
		Passed:      passed, Total: len(rows), Succeeded: b.Succeeded(), Invalid: invalid, Samples: rows, CaseSHA256: hashes,
	}, nil
}

func (r ResultV1) JSON() ([]byte, error) { return json.MarshalIndent(r, "", "  ") }
