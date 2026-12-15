package main

import rqgtest "rqgtest"

// Missing Equals: this must fail the native Go compiler.
type Illegal struct{ rqgtest.TestCase[int, int] }

func (Illegal) GetEntrypoint() func(int) int { return func(i int) int { return i } }
func (Illegal) GetInputData() []int          { return []int{3} }
func (Illegal) GetOutputData() []int         { return []int{3} }

var _ rqgtest.Case[int, int] = Illegal{}

func main() {}
