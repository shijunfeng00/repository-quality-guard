package fixture;

import dev.rqgtest.*;
import java.util.List;

public final class BehaviorCases {
    private BehaviorCases() {}
    @CaseContract public static final class BrokenAdd extends TestCase<Integer,Integer> {
        public CheckedFunction<Integer,Integer> getEntrypoint() { return x -> x + 6; }
        public List<Integer> getInputData() { return List.of(1,2); }
        public List<Integer> getOutputData() { return List.of(6,8); }
        public boolean equals(Integer expected, Object actual) { return expected.equals(actual); }
    }
    @CaseContract public static final class OracleThrows extends TestCase<Integer,Integer> {
        public CheckedFunction<Integer,Integer> getEntrypoint() { return x -> x; }
        public List<Integer> getInputData() { return List.of(1,2); }
        public List<Integer> getOutputData() { return List.of(1,2); }
        public boolean equals(Integer expected, Object actual) {
            if (expected == 1) throw new IllegalStateException("oracle failure");
            return expected.equals(actual);
        }
    }
    @CaseContract public static final class ExpectException extends TestCase<Integer,String> {
        public ExpectException() { super(Outcome.EXCEPTION); }
        public CheckedFunction<Integer,String> getEntrypoint() { return x -> { if (x == 1) throw new IllegalArgumentException("bad"); return "ok"; }; }
        public List<Integer> getInputData() { return List.of(1,2); }
        public List<String> getOutputData() { return List.of("bad","bad"); }
        public boolean equals(String expected, Object actual) { return actual instanceof IllegalArgumentException e && expected.equals(e.getMessage()); }
    }
    public static class BrokenCounter implements AutoCloseable {
        private int current;
        static int closed;
        public int next(int delta) { current += delta; if (delta == 3) throw new IllegalStateException("step failed"); return current; }
        @Override public void close() { closed++; }
    }
    @CaseContract public static final class BrokenStateful extends StatefulTestCase<BrokenCounter,Integer,Integer> {
        public Factory<BrokenCounter> getEntrypoint() { return BrokenCounter::new; }
        public List<Step<BrokenCounter,Integer,Integer>> getInputData() { return List.of(
            new Step<>(BrokenCounter::next,1), new Step<>(BrokenCounter::next,3),new Step<>(BrokenCounter::next,2)); }
        public List<Integer> getOutputData() { return List.of(1,4,6); }
        public boolean equals(Integer expected, Object actual) { return expected.equals(actual); }
    }
    public static void verify() {
        var broken = TestUnit.run(new BrokenAdd(), "broken", 10).samples();
        if (broken.size()!=2 || broken.get(0).status()!=SampleResult.Status.FAIL || broken.get(1).status()!=SampleResult.Status.PASS) throw new AssertionError("normal failure ledger");
        var invalid = TestUnit.run(new OracleThrows(),"oracle",10).samples();
        if (invalid.size()!=2 || invalid.get(0).status()!=SampleResult.Status.INVALID || invalid.get(1).status()!=SampleResult.Status.PASS) throw new AssertionError("oracle invalid ledger");
        var errors = TestUnit.run(new ExpectException(),"exception",10).samples();
        if (errors.size()!=2 || errors.get(0).status()!=SampleResult.Status.PASS || errors.get(1).status()!=SampleResult.Status.FAIL) throw new AssertionError("exception contract ledger");
        var partial = TestUnit.runStateful(new BrokenStateful(),"state",10).samples();
        if (partial.size()!=3 || partial.get(0).status()!=SampleResult.Status.PASS || partial.get(1).status()!=SampleResult.Status.FAIL || partial.get(2).status()!=SampleResult.Status.PASS || BrokenCounter.closed!=1) throw new AssertionError("state lifecycle and partial ledger");
        var limited = TestUnit.run(new BrokenAdd(),"limited",1).samples();
        if (limited.size()!=2 || limited.get(1).status()!=SampleResult.Status.INVALID) throw new AssertionError("bounded results");
        System.out.println("Java failure / Oracle / state / maxSamples: 5/5 PASS");
    }
}
