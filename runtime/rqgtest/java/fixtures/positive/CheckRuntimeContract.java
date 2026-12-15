package fixture;
import dev.rqgtest.*;
import java.util.List;
/** This fixture is compiled with -proc:none to simulate a build without the contract processor. */
public final class CheckRuntimeContract extends TestCase<Integer,Integer> {
    public CheckedFunction<Integer,Integer> getEntrypoint() { return x -> x; }
    public List<Integer> getInputData() { return List.of(1); }
    public List<Integer> getOutputData() { return List.of(1); }
    public boolean equals(Integer expected,Object actual) { return expected.equals(actual); }
    public static void main(String[] args) {
        try {
            TestUnit.run(new CheckRuntimeContract(),"unregistered",10);
            throw new AssertionError("Case unexpectedly accepted without @CaseContract");
        } catch (IllegalArgumentException rejected) {
            System.out.println("Case without compile-time checks refused at runtime");
        }
    }
}
