// Package production supplies independent observable production targets for
// native rqgtest conformance tests; it is not an SDK implementation.
package production

func Add(values [2]int) int  { return values[0] + values[1] }
func BrokenAdd(_ [2]int) int { return 0 }
func RefactoredAdd(values [2]int) int {
	sum := values[0]
	sum += values[1]
	return sum
}

type Counter struct{ value int }

func NewCounter() *Counter { return &Counter{} }
func AddToCounter(c *Counter, amount int) int {
	c.value += amount
	return c.value
}
func BrokenCounterAdd(c *Counter, amount int) int {
	c.value += amount + 1
	return c.value
}
func RefactoredCounterAdd(c *Counter, amount int) int {
	next := c.value + amount
	c.value = next
	return next
}
