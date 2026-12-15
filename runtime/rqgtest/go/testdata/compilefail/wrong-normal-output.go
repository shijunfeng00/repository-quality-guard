package main

import rqgtest "rqgtest"

type Wrong struct{ rqgtest.TestCase[int, int] }

func (Wrong) GetEntrypoint() func(int) int { return func(i int) int { return i } }
func (Wrong) GetInputData() []int          { return []int{1} }
func (Wrong) GetOutputData() []string      { return []string{"1"} }
func (Wrong) Equals(x, y int) bool         { return x == y }

var _ rqgtest.Case[int, int] = Wrong{}

func main() {}
