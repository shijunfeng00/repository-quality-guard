package dev.rqgtest;

import java.util.List;

/** Stateful Case: one receiver is constructed and every step uses that receiver. */
public abstract class StatefulTestCase<S,I,O> extends ITestCase<StatefulTestCase.Factory<S>, List<StatefulTestCase.Step<S,I,O>>, O> {
    @FunctionalInterface public interface Factory<S> { S create() throws Exception; }
    @FunctionalInterface public interface Operation<S,I,O> { O apply(S state, I input) throws Exception; }
    public record Step<S,I,O>(Operation<S,I,O> operation, I input) {
        public Step { java.util.Objects.requireNonNull(operation); }
        public O run(S state) throws Exception { return operation.apply(state, input); }
    }
    protected StatefulTestCase() { this(Outcome.RETURN); }
    protected StatefulTestCase(Outcome outcome) { super(outcome); }
}
