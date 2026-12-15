package fixture;
import dev.rqgtest.*;
import java.util.List;
@CaseContract public final class MissingOracle extends TestCase<Integer,Integer> {
    public CheckedFunction<Integer,Integer> getEntrypoint(){ return x -> x; }
    public List<Integer> getInputData(){return List.of(1);}
    public List<Integer> getOutputData(){return List.of(1);}
}
