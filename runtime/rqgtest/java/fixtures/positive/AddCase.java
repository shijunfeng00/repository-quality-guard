package fixture;
import dev.rqgtest.*;
import java.util.List;
@CaseContract public final class AddCase extends TestCase<Integer,Integer> {
    public CheckedFunction<Integer,Integer> getEntrypoint(){ return Calculator::add; }
    public List<Integer> getInputData(){ return List.of(2,4); }
    public List<Integer> getOutputData(){ return List.of(7,9); }
    public boolean equals(Integer expected, Object actual){ return expected.equals(actual); }
}
