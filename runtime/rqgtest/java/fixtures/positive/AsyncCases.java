package fixture;

import dev.rqgtest.*;
import java.util.List;
import java.util.concurrent.CompletableFuture;

/** Real async production invocation, expected errors, and strictly ordered state steps. */
public final class AsyncCases {
    private AsyncCases() {}

    @CaseContract public static final class AsyncAdd extends TestCase<Integer,Integer> {
        public CheckedFunction<Integer,Integer> getEntrypoint() {
            return AsyncEntrypoint.normal(x -> CompletableFuture.supplyAsync(() -> x + 3));
        }
        public List<Integer> getInputData() { return List.of(1, 2); }
        public List<Integer> getOutputData() { return List.of(4, 5); }
        public boolean equals(Integer expected, Object actual) { return expected.equals(actual); }
    }
    @CaseContract public static final class AsyncThrows extends TestCase<Integer,String> {
        public AsyncThrows() { super(Outcome.EXCEPTION); }
        public CheckedFunction<Integer,String> getEntrypoint() {
            return AsyncEntrypoint.normal(x -> CompletableFuture.supplyAsync(() -> {
                throw new IllegalArgumentException("async:"+x);
            }));
        }
        public List<Integer> getInputData() { return List.of(1); }
        public List<String> getOutputData() { return List.of("async:1"); }
        public boolean equals(String expected, Object actual) {
            return actual instanceof IllegalArgumentException error && expected.equals(error.getMessage());
        }
    }
    public static final class Counter implements AutoCloseable {
        static int closed;
        int value;
        public CompletableFuture<Integer> add(int delta) {
            // Reads the receiver before completion; TestUnit must never start the next step early.
            return CompletableFuture.supplyAsync(() -> { value += delta; return value; });
        }
        @Override public void close() { closed++; }
    }
    @CaseContract public static final class AsyncCounter extends StatefulTestCase<Counter,Integer,Integer> {
        public Factory<Counter> getEntrypoint() { return Counter::new; }
        public List<Step<Counter,Integer,Integer>> getInputData() {
            var operation = AsyncEntrypoint.<Counter,Integer,Integer>stateful((state, input) -> state.add(input));
            return List.of(new Step<>(operation,2), new Step<>(operation,3));
        }
        public List<Integer> getOutputData() { return List.of(2,5); }
        public boolean equals(Integer expected, Object actual) { return expected.equals(actual); }
    }
    public static void verify() {
        if (!TestUnit.run(new AsyncAdd(), "async_add", 10).passed()) throw new AssertionError("async return values");
        if (!TestUnit.run(new AsyncThrows(), "async_exception", 10).passed()) throw new AssertionError("unwrapped async exception");
        if (!TestUnit.runStateful(new AsyncCounter(), "async_state", 10).passed() || Counter.closed != 1)
            throw new AssertionError("async state ordering and close");
        var limited = TestUnit.run(new AsyncAdd(), "async_limited", 1).samples();
        if (limited.size() != 2 || limited.get(1).status() != SampleResult.Status.INVALID)
            throw new AssertionError("async sample limit");
        System.out.println("Java async production/exception/state/limit: 4/4 PASS");
    }
}
