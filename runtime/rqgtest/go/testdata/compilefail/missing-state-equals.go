package main

import rqgtest "rqgtest"

type Wrong struct {
	rqgtest.StatefulTestCase[*int, int, int]
}

func (Wrong) GetEntrypoint() func() *int                        { return func() *int { a := 0; return &a } }
func (Wrong) GetInputData() []rqgtest.StateStep[*int, int, int] { return nil }
func (Wrong) GetOutputData() []int                              { return nil }

var _ rqgtest.StatefulCase[*int, int, int] = Wrong{}

func main() {}
