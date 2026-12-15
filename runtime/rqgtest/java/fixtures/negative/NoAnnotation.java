package fixture;
import dev.rqgtest.*;
import java.util.List;
public final class NoAnnotation extends TestCase<Integer,Integer> {
    public CheckedFunction<Integer,Integer> getEntrypoint(){return x -> x;}
    public List<Integer> getInputData(){return List.of(1);}
    public List<Integer> getOutputData(){return List.of(1);}
    public boolean equals(Integer expected,Object actual){return expected.equals(actual);}
}
