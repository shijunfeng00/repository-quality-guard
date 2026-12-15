package dev.rqgtest;

import java.util.List;

/** Standard user Case root. Subclass directly, annotate with @CaseContract. */
public abstract class TestCase<I, O> extends ITestCase<TestCase.CheckedFunction<I,O>, List<I>, O> {
    @FunctionalInterface public interface CheckedFunction<I,O> {
        O apply(I input) throws Exception;
    }
    protected TestCase() { this(Outcome.RETURN); }
    protected TestCase(Outcome outcome) { super(outcome); }
}
