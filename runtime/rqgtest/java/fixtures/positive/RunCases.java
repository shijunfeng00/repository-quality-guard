package fixture;
import dev.rqgtest.*;
public final class RunCases {
    public static void main(String[] args) throws Exception {
        BatchResult ordinary = TestUnit.run(new AddCase(), "add", 10);
        BatchResult stateful = TestUnit.runStateful(new CounterCase(), "counter", 10);
        if (!ordinary.passed() || !stateful.passed() || ordinary.samples().size()!=2 || stateful.samples().size()!=2) throw new AssertionError("unexpected result");
        System.out.println("Java native TestUnit: 4/4 PASS");
        BehaviorCases.verify();
        AsyncCases.verify();
        SelectionCases.verify();
        if (!TestUnit.run(new PairCase(),"pair", 10).passed()) throw new AssertionError("typed tuple");
        if (args.length>0) {
            String json = ResultV1.toJson(ordinary,"fixture.Calculator.add",java.util.List.of(java.nio.file.Path.of(args[0])));
            System.out.println("RQGTEST_RESULT_V1:"+json);
            var selected = CaseSelection.runExact("selected_add", CaseSelection.normal("selected_add",new AddCase(),10));
            System.out.println("RQGTEST_SELECTED_V1:"+ResultV1.toJson(selected,"fixture.Calculator.add",java.util.List.of(java.nio.file.Path.of(args[0]))));
        }
    }
}
