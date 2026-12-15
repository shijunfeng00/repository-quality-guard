package rqgtest

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func TestResultV1Evidence(t *testing.T) {
	p := filepath.Join(t.TempDir(), "case.go")
	b := []byte("package production\nfunc F(i int)int{return i+1}\n")
	if err := os.WriteFile(p, b, 0600); err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		name   string
		batch  BatchResult
		wantOK bool
	}{
		{"pass", BatchResult{Samples: []SampleResult{{Status: "PASS"}}}, true},
		{"fail", BatchResult{Samples: []SampleResult{{Status: "PASS"}, {Status: "FAIL", Detail: "mismatch"}}}, false},
		{"invalid", BatchResult{Samples: []SampleResult{{Status: "PASS"}, {Status: "INVALID", Detail: "source"}}, Invalid: "source changed"}, false},
	}
	for _, tt := range cases {
		t.Run(tt.name, func(t *testing.T) {
			r, err := ToResultV1(tt.batch, "Case", "production.F", p)
			if err != nil {
				t.Fatal(err)
			}
			if r.Succeeded != tt.wantOK {
				t.Fatalf("incorrect status: %+v", r)
			}
			sum := sha256.Sum256(b)
			if r.CaseSHA256[p] != hex.EncodeToString(sum[:]) {
				t.Fatal("not actual source hash")
			}
			data, err := r.JSON()
			if err != nil {
				t.Fatal(err)
			}
			var decoded map[string]any
			if err := json.Unmarshal(data, &decoded); err != nil {
				t.Fatal(err)
			}
			if decoded["protocol_version"] != "rqgtest/result/v1" || decoded["language"] != "go" || decoded["total"] != float64(len(tt.batch.Samples)) {
				t.Fatal(string(data))
			}
			if r.Samples[0].Name != "Case[1]" {
				t.Fatal("unrecognized row identity")
			}
		})
	}
	if _, err := ToResultV1(BatchResult{}, "Case", "target", p); err == nil {
		t.Fatal("zero-observation must fail")
	}
	if _, err := ToResultV1(BatchResult{Samples: []SampleResult{{Status: "PASS"}}}, "Case", "target", p+".missing"); err == nil {
		t.Fatal("missing source must not be guessed")
	}
	if _, err := ToResultV1(BatchResult{Samples: []SampleResult{{Status: "UNKNOWN"}}}, "Case", "target", p); err == nil {
		t.Fatal("unknown sample must be rejected")
	}
}
