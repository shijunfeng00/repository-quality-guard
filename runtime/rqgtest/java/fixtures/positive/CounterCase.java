package fixture;
import dev.rqgtest.*;
import java.util.List;
@CaseContract public final class CounterCase extends StatefulTestCase<Calculator.Counter,Integer,Integer> {
    public Factory<Calculator.Counter> getEntrypoint(){ return Calculator.Counter::new; }
    public List<Step<Calculator.Counter,Integer,Integer>> getInputData(){return List.of(new Step<>(Calculator.Counter::next,2),new Step<>(Calculator.Counter::next,3));}
    public List<Integer> getOutputData(){return List.of(2,5);}
    public boolean equals(Integer expected, Object actual){return expected.equals(actual);}
}
