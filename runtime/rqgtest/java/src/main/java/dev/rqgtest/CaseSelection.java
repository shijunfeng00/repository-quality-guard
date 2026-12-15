package dev.rqgtest;

import java.util.HashSet;
import java.util.List;
import java.util.Objects;
import java.util.Set;
import java.util.function.Supplier;

/** Exact native Case selection without executing a non-selected production entrypoint. */
public final class CaseSelection {
    private CaseSelection() {}
    public sealed interface Registration permits Entry {
        String id();
        BatchResult run();
    }
    private record Entry(String id, Supplier<BatchResult> action) implements Registration {
        public BatchResult run() { return action.get(); }
    }
    public static <I,O> Registration normal(String id, TestCase<I,O> c, int maxSamples) {
        verify(id,c,TestCase.class,maxSamples);
        return new Entry(id,() -> TestUnit.run(c,id,maxSamples));
    }
    public static <S,I,O> Registration stateful(String id, StatefulTestCase<S,I,O> c, int maxSamples) {
        verify(id,c,StatefulTestCase.class,maxSamples);
        return new Entry(id,() -> TestUnit.runStateful(c,id,maxSamples));
    }
    public static BatchResult runExact(String id, Registration... registered) {
        validateAll(registered);
        requireId(id);
        for (var entry : registered) if (entry.id().equals(id)) return entry.run();
        throw new IllegalArgumentException("unknown rqgtest Case ID: " + id);
    }
    public static List<BatchResult> runAll(Registration... registered) {
        validateAll(registered);
        return java.util.Arrays.stream(registered).map(Registration::run).toList();
    }
    private static void validateAll(Registration[] cases) {
        if (cases == null || cases.length == 0) throw new IllegalArgumentException("at least one registered Case required");
        Set<String> names = new HashSet<>();
        for (Registration c : cases) {
            if (c == null) throw new IllegalArgumentException("null registered Case");
            requireId(c.id());
            if (!names.add(c.id())) throw new IllegalArgumentException("duplicate rqgtest Case ID: " + c.id());
        }
    }
    private static void verify(String id, Object c, Class<?> root, int maxSamples) {
        requireId(id);
        Objects.requireNonNull(c,"Case required");
        if (maxSamples <= 0) throw new IllegalArgumentException("maxSamples must be positive");
        if (c.getClass().getSuperclass() != root || !c.getClass().isAnnotationPresent(CaseContract.class)) {
            throw new IllegalArgumentException("Case must directly extend annotated standard root");
        }
    }
    private static void requireId(String id) {
        if (id == null || !id.matches("[A-Za-z0-9_.-]+")) throw new IllegalArgumentException("invalid single-segment rqgtest Case ID");
    }
}
