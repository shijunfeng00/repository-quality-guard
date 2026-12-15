package fixture;

import dev.rqgtest.CaseContract;
import dev.rqgtest.TestCase;
import dev.rqgtest.StatefulTestCase;
import dev.rqgtest.junit.JupiterCases;
import dev.rqgtest.AsyncEntrypoint;
import java.util.concurrent.CompletableFuture;
import org.junit.jupiter.api.DynamicTest;
import org.junit.jupiter.api.TestFactory;
import org.junit.jupiter.api.Tag;

import java.util.List;
import java.util.stream.Stream;

public class NativeCaseTest {
    @CaseContract public static final class Add extends TestCase<Integer,Integer> {
        public CheckedFunction<Integer,Integer> getEntrypoint() { return x -> x + 1; }
        public List<Integer> getInputData() { return List.of(1,2); }
        public List<Integer> getOutputData() { return List.of(2,3); }
        public boolean equals(Integer expected, Object actual) { return expected.equals(actual); }
    }
    static final class Counter { int value; int inc(int delta) { value+=delta; return value; } }
    @CaseContract public static final class Count extends StatefulTestCase<Counter,Integer,Integer> {
        public Factory<Counter> getEntrypoint() { return Counter::new; }
        public List<Step<Counter,Integer,Integer>> getInputData() { return List.of(new Step<>(Counter::inc, 2), new Step<>(Counter::inc, 1)); }
        public List<Integer> getOutputData() { return List.of(2,3); }
        public boolean equals(Integer expected, Object actual) { return expected.equals(actual); }
    }
    @CaseContract public static final class Broken extends TestCase<Integer,Integer> {
        public CheckedFunction<Integer,Integer> getEntrypoint() { return x -> x + 10; }
        public List<Integer> getInputData() { return List.of(1); }
        public List<Integer> getOutputData() { return List.of(2); }
        public boolean equals(Integer expected, Object actual) { return expected.equals(actual); }
    }
    @CaseContract public static final class Async extends TestCase<Integer,Integer> {
        public CheckedFunction<Integer,Integer> getEntrypoint() {
            return AsyncEntrypoint.normal(x -> CompletableFuture.supplyAsync(() -> x*2));
        }
        public List<Integer> getInputData() { return List.of(2); }
        public List<Integer> getOutputData() { return List.of(4); }
        public boolean equals(Integer expected, Object actual) { return expected.equals(actual); }
    }
    @TestFactory Stream<DynamicTest> acceptedCases() {
        return JupiterCases.dynamicTests(JupiterCases.normal("real_add", new Add(), 10), JupiterCases.stateful("stateful", new Count(), 10), JupiterCases.normal("async", new Async(), 10));
    }
    @Tag("negative-rqgtest") @TestFactory Stream<DynamicTest> rejectedCase() {
        return JupiterCases.dynamicTests(JupiterCases.normal("wrong_oracle", new Broken(), 10));
    }
}
