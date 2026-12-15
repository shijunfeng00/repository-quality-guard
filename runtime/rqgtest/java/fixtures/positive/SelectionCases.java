package fixture;

import dev.rqgtest.*;
import java.util.List;

/** Verifies that selection does not execute unselected production code. */
public final class SelectionCases {
    private SelectionCases() {}
    static int productionCalls;
    @CaseContract public static final class A extends TestCase<Integer,Integer> {
        public CheckedFunction<Integer,Integer> getEntrypoint() { return n -> {productionCalls++; return n + 1;}; }
        public List<Integer> getInputData() { return List.of(1); }
        public List<Integer> getOutputData() { return List.of(2); }
        public boolean equals(Integer expected,Object actual) {return expected.equals(actual);}
    }
    @CaseContract public static final class B extends TestCase<Integer,Integer> {
        public CheckedFunction<Integer,Integer> getEntrypoint() { return n -> {productionCalls+=1000; return n + 1;}; }
        public List<Integer> getInputData() { return List.of(1); }
        public List<Integer> getOutputData() { return List.of(2); }
        public boolean equals(Integer expected,Object actual) {return expected.equals(actual);}
    }
    public static void verify() {
        var first=CaseSelection.normal("first", new A(),10);
        var second=CaseSelection.normal("second",new B(),10);
        if (!CaseSelection.runExact("first",first,second).passed() || productionCalls != 1) throw new AssertionError("exact selection executed wrong Case");
        try {
            CaseSelection.runExact("missing",first,second);
            throw new AssertionError("missing Case selected successfully");
        } catch (IllegalArgumentException expected) { if (productionCalls!=1) throw new AssertionError("missing selection invoked production"); }
        try {
            CaseSelection.runExact("first",first,first);
            throw new AssertionError("duplicate Case selected successfully");
        } catch (IllegalArgumentException expected) { if (productionCalls!=1) throw new AssertionError("partial registration invoked production"); }
        var results=CaseSelection.runAll(first,second);
        if (results.size()!=2 || !results.get(0).passed() || !results.get(1).passed() || productionCalls!=1002) throw new AssertionError("runAll contract");
        System.out.println("Java exact selection and atomic registration: 4/4 PASS");
    }
}
