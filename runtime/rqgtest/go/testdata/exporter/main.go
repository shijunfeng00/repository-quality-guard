package main

import (
	"fmt"
	"os"
	"rqgtest"
	"rqgtest/testdata/production"
)

// ExportCase exercises the actual public production API through the mandatory
// four-method rqgtest contract. No SampleResult is fabricated by this fixture.
type ExportCase struct {
	rqgtest.TestCase[[2]int, int]
	mode string
}

func (c *ExportCase) GetEntrypoint() func([2]int) int { return production.Add }
func (c *ExportCase) GetInputData() [][2]int {
	if c.mode == "PASS" {
		return [][2]int{{1, 1}}
	}
	return [][2]int{{1, 1}, {2, 2}}
}
func (c *ExportCase) GetOutputData() []int {
	if c.mode == "PASS" {
		return []int{2}
	}
	if c.mode == "FAIL" {
		return []int{2, 5}
	}
	return []int{2, 4}
}
func (c *ExportCase) Equals(expected, actual int) bool {
	if c.mode == "INVALID" && expected == 4 {
		panic("oracle deliberately failed")
	}
	return expected == actual
}

func main() {
	if len(os.Args) != 4 {
		panic("usage: exporter PASS|FAIL|INVALID source output")
	}
	kind, source, filename := os.Args[1], os.Args[2], os.Args[3]
	if kind != "PASS" && kind != "FAIL" && kind != "INVALID" {
		panic("unknown fixture status")
	}
	batch := rqgtest.RunWithLimit[[2]int, int](&ExportCase{mode: kind}, 3)
	report, err := rqgtest.ToResultV1(batch, "ExternalConsumerCase", "production.Add", source)
	if err != nil {
		panic(err)
	}
	data, err := report.JSON()
	if err != nil {
		panic(err)
	}
	if err = os.WriteFile(filename, data, 0600); err != nil {
		panic(err)
	}
	fmt.Printf("%s: %d/%d, succeeded=%t\n", kind, report.Passed, report.Total, report.Succeeded)
}
