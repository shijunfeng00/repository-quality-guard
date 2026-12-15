package fixture;
import dev.rqgtest.*;
import java.util.List;
@CaseContract public final class WrongEntrypoint extends TestCase<Integer,Integer> {
    public String getEntrypoint(){return "not a function";}
    public List<Integer> getInputData(){return List.of(1);}
    public List<Integer> getOutputData(){return List.of(1);}
    public boolean equals(Integer expected,Object actual){return true;}
}
