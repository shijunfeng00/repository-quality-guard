package production

import (
	"errors"
	"fmt"
)

var ErrNegative = errors.New("negative value")

func WithError(n int) (int, error) {
	if n < 0 {
		return 0, fmt.Errorf("invalid input: %w", ErrNegative)
	}
	if n == 99 {
		panic("production-99")
	}
	return n * 2, nil
}

type FailureCounter struct{ sum int }

func NewFailureCounter() (*FailureCounter, error) { return &FailureCounter{}, nil }
func AddMaybeFail(c *FailureCounter, n int) (int, error) {
	if n < 0 {
		return 0, ErrNegative
	}
	if n == 99 {
		panic("counter-99")
	}
	c.sum += n
	return c.sum, nil
}
func AddMaybePanic(c *FailureCounter, n int) int {
	if n == 99 {
		panic("state-step-99")
	}
	c.sum += n
	return c.sum
}
func NewPlainFailureCounter() *FailureCounter { return &FailureCounter{} }
