package fixture;

import dev.rqgtest.CaseContract;
import dev.rqgtest.TestCase.CheckedFunction;
import dev.rqgtest.SampleResult;
import dev.rqgtest.TestCase;
import dev.rqgtest.TestUnit;
import java.util.List;

public final class BehaviorRefactorCases {
    private BehaviorRefactorCases() {}

    @CaseContract
    public static final class ArithmeticCase extends TestCase<Integer,Integer> {
        private final CheckedFunction<Integer,Integer> entrypoint;
        public ArithmeticCase(CheckedFunction<Integer,Integer> entrypoint) { this.entrypoint = entrypoint; }
        public CheckedFunction<Integer,Integer> getEntrypoint() { return entrypoint; }
        public List<Integer> getInputData() { return List.of(0,2,-3); }
        public List<Integer> getOutputData() { return List.of(1,3,-2); }
        public boolean equals(Integer expected, Object actual) { return expected.equals(actual); }
    }

    public static void main(String[] args) {
        verify(ArithmeticProduction::addOne, SampleResult.Status.PASS);
        verify(ArithmeticProduction::addOneBroken, SampleResult.Status.FAIL);
        verify(ArithmeticProduction::addOneRefactored, SampleResult.Status.PASS);
        System.out.println("Java public behavior/refactor: 3/3 PASS");
    }

    private static void verify(CheckedFunction<Integer,Integer> production, SampleResult.Status status) {
        var ledger = TestUnit.run(new ArithmeticCase(production), "public-add", 3).samples();
        if (ledger.size() != 3) { throw new AssertionError("missing production observations"); }
        for (var sample : ledger) {
            if (sample.status() != status) { throw new AssertionError("unexpected behavior: " + sample.status()); }
        }
    }
}
