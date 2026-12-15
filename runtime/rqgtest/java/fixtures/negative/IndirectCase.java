package fixture;
import dev.rqgtest.*;
import java.util.List;
abstract class Intermediary extends TestCase<Integer,Integer> {}
@CaseContract public final class IndirectCase extends Intermediary {
    public CheckedFunction<Integer,Integer> getEntrypoint(){return x -> x;}
    public List<Integer> getInputData(){return List.of(1);}
    public List<Integer> getOutputData(){return List.of(1);}
    public boolean equals(Integer expected,Object actual){return expected.equals(actual);}
}
