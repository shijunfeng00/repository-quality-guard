package dev.rqgtest;

import java.util.ArrayList;
import java.util.List;
import java.util.Objects;

/** Single trusted execution owner: cases supply real production entrypoint + independent expectations. */
public final class TestUnit {
    private TestUnit() {}

    public static <I,O> BatchResult run(TestCase<I,O> test, String id, int maxSamples) {
        requireLeaf(test, TestCase.class);
        requireLimit(id, maxSamples);
        final var call = Objects.requireNonNull(test.getEntrypoint());
        var inputs = Objects.requireNonNull(test.getInputData());
        var expected = Objects.requireNonNull(test.getOutputData());
        if (inputs.isEmpty() || inputs.size() != expected.size()) throw new IllegalArgumentException("nonempty aligned inputs and expected required");
        var results = new ArrayList<SampleResult>();
        for (int index = 0; index < inputs.size(); index++) {
            if (index == maxSamples) { invalid(results, id, index, "maxSamples exceeded"); break; }
            try {
                var actual = call.apply(inputs.get(index));
                compare(test, id, index, expected.get(index), actual, false, results);
            } catch (Throwable err) {
                if (err instanceof VirtualMachineError error) throw error;
                if (err instanceof ThreadDeath death) throw death;
                compare(test, id, index, expected.get(index), err, true, results);
            }
        }
        return new BatchResult(results);
    }

    public static <S,I,O> BatchResult runStateful(StatefulTestCase<S,I,O> test, String id, int maxSamples) {
        requireLeaf(test, StatefulTestCase.class);
        requireLimit(id, maxSamples);
        var steps = Objects.requireNonNull(test.getInputData());
        var expected = Objects.requireNonNull(test.getOutputData());
        if (steps.isEmpty() || steps.size() != expected.size()) throw new IllegalArgumentException("nonempty aligned steps and expected required");
        var results = new ArrayList<SampleResult>();
        S receiver;
        try { receiver = Objects.requireNonNull(test.getEntrypoint()).create(); }
        catch (Throwable err) {
            if (err instanceof VirtualMachineError error) throw error;
                if (err instanceof ThreadDeath death) throw death;
            invalid(results, id, 0, "receiver construction failed");
            return new BatchResult(results);
        }
        try {
            for (int i = 0; i < steps.size(); i++) {
                if (i == maxSamples) { invalid(results, id, i, "maxSamples exceeded"); break; }
                try {
                    var actual = Objects.requireNonNull(steps.get(i)).run(receiver);
                    compare(test, id, i, expected.get(i), actual, false, results);
                } catch (Throwable err) {
                    if (err instanceof VirtualMachineError error) throw error;
                if (err instanceof ThreadDeath death) throw death;
                    compare(test, id, i, expected.get(i), err, true, results);
                }
            }
        } finally {
            if (receiver instanceof AutoCloseable closeable) {
                try { closeable.close(); }
                catch (Exception err) { results.add(new SampleResult(id+"[cleanup]", SampleResult.Status.INVALID, "receiver cleanup failed")); }
            }
        }
        return new BatchResult(results);
    }

    private static void requireLeaf(Object test, Class<?> root) {
        Objects.requireNonNull(test);
        if (test.getClass().getSuperclass() != root || !test.getClass().isAnnotationPresent(CaseContract.class)) {
            throw new IllegalArgumentException("Case must be an annotated direct standard Case leaf");
        }
    }
    private static void requireLimit(String id, int maxSamples) {
        if (id == null || id.isBlank() || maxSamples < 1) throw new IllegalArgumentException("nonempty Case ID and positive sample limit required");
    }
    private static <E,I,O> void compare(ITestCase<E,I,O> test, String id, int index, O expected, Object actual, boolean threw, List<SampleResult> out) {
        String sample = id+"["+(index+1)+"]";
        if (test.outcome() == ITestCase.Outcome.RETURN && threw) {
            out.add(new SampleResult(sample, SampleResult.Status.FAIL,"unexpected production exception")); return;
        }
        if (test.outcome() == ITestCase.Outcome.EXCEPTION && !threw) {
            out.add(new SampleResult(sample, SampleResult.Status.FAIL,"expected exception, returned")); return;
        }
        try {
            boolean matches = test.equals(expected, actual);
            out.add(new SampleResult(sample, matches ? SampleResult.Status.PASS : SampleResult.Status.FAIL,
                matches ? "" : "Oracle mismatch"));
        } catch (Throwable err) {
            if (err instanceof VirtualMachineError error) throw error;
                if (err instanceof ThreadDeath death) throw death;
            out.add(new SampleResult(sample, SampleResult.Status.INVALID,"Oracle threw"));
        }
    }
    private static void invalid(List<SampleResult> out, String id, int index, String detail) {
        out.add(new SampleResult(id+"["+(index+1)+"]", SampleResult.Status.INVALID, detail));
    }
}
