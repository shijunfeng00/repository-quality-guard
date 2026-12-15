package main

import rqgtest "rqgtest"

type Wrong struct {
	rqgtest.StatefulTestCase[*int, int, int]
}

func (Wrong) GetEntrypoint() func() int                         { return func() int { return 1 } }
func (Wrong) GetInputData() []rqgtest.StateStep[*int, int, int] { return nil }
func (Wrong) GetOutputData() []int                              { return nil }
func (Wrong) Equals(x, y int) bool                              { return x == y }

var _ rqgtest.StatefulCase[*int, int, int] = Wrong{}

func main() {}
