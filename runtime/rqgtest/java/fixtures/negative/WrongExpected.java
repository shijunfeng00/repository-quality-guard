package fixture;
import dev.rqgtest.*;
import java.util.List;
@CaseContract public final class WrongExpected extends TestCase<Integer,Integer> {
    public CheckedFunction<Integer,Integer> getEntrypoint(){return x -> x;}
    public List<Integer> getInputData(){return List.of(1);}
    public List<String> getOutputData(){return List.of("wrong type");}
    public boolean equals(Integer expected,Object actual){return expected.equals(actual);}
}
