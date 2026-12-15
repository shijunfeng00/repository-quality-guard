package dev.rqgtest;

import java.util.List;

/** Internal base only; user-facing roots are TestCase and StatefulTestCase. */
abstract class ITestCase<Entry, Inputs, Expected> {
    public enum Outcome { RETURN, EXCEPTION }
    private final Outcome outcome;

    protected ITestCase(Outcome outcome) {
        this.outcome = java.util.Objects.requireNonNull(outcome);
    }

    public final Outcome outcome() { return outcome; }
    public abstract Entry getEntrypoint();
    public abstract Inputs getInputData();
    public abstract List<Expected> getOutputData();
    public abstract boolean equals(Expected expected, Object actual);
}
