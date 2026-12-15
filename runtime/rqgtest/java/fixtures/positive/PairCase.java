package fixture;
import dev.rqgtest.*;
import java.util.List;
/** Native Java record retains positional structure without Object[] in the core. */
@CaseContract public final class PairCase extends TestCase<PairCase.Pair,Integer> {
    public record Pair(int a,int b) {}
    public CheckedFunction<Pair,Integer> getEntrypoint(){return p -> p.a()+p.b();}
    public List<Pair> getInputData(){return List.of(new Pair(2,3),new Pair(4,1));}
    public List<Integer> getOutputData(){return List.of(5,5);}
    public boolean equals(Integer expected,Object actual){return expected.equals(actual);}
}
