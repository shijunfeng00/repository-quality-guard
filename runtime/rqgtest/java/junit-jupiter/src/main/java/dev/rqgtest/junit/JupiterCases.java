package dev.rqgtest.junit;

import dev.rqgtest.BatchResult;
import dev.rqgtest.CaseContract;
import dev.rqgtest.StatefulTestCase;
import dev.rqgtest.TestCase;
import dev.rqgtest.TestUnit;
import org.junit.jupiter.api.DynamicTest;

import java.util.Arrays;
import java.util.HashSet;
import java.util.Objects;
import java.util.Set;
import java.util.stream.Stream;

/** Native JUnit Jupiter discovery/dispatch; all assertions are owned by rqgtest TestUnit. */
public final class JupiterCases {
    private JupiterCases() {}

    /** Sealed registration boundary: arbitrary Jupiter callbacks are not rqgtest Cases. */
    public sealed interface RegisteredCase permits Entry {
        String id();
        BatchResult run();
    }
    private record Entry(String id, java.util.function.Supplier<BatchResult> runner) implements RegisteredCase {
        public BatchResult run() { return runner.get(); }
    }

    public static <I,O> RegisteredCase normal(String id, TestCase<I,O> testCase, int limit) {
        validateShape(id, testCase, TestCase.class, limit);
        return new Entry(id, () -> TestUnit.run(testCase, id, limit));
    }

    public static <S,I,O> RegisteredCase stateful(String id, StatefulTestCase<S,I,O> testCase, int limit) {
        validateShape(id, testCase, StatefulTestCase.class, limit);
        return new Entry(id, () -> TestUnit.runStateful(testCase, id, limit));
    }

    /**
     * Call from a user's @TestFactory method. JUnit owns native scheduling and
     * reporting, not entrypoint execution, expected results, or Oracle comparison.
     * The entire batch is validated before any DynamicTest can be scheduled.
     */
    public static Stream<DynamicTest> dynamicTests(RegisteredCase... cases) {
        if (cases == null || cases.length == 0) throw new IllegalArgumentException("at least one rqgtest Case required");
        Set<String> names = new HashSet<>();
        for (RegisteredCase c : cases) {
            if (c == null) throw new IllegalArgumentException("null rqgtest Case registration");
            validateID(c.id());
            if (!names.add(c.id())) throw new IllegalArgumentException("duplicate rqgtest Case ID: " + c.id());
        }
        return Arrays.stream(cases).map(c -> DynamicTest.dynamicTest(c.id(), () -> {
            BatchResult result = c.run();
            if (!result.passed()) throw new AssertionError("rqgtest Case " + c.id() + " failed: " + result.samples());
        }));
    }

    private static void validateShape(String id, Object testCase, Class<?> root, int limit) {
        validateID(id);
        Objects.requireNonNull(testCase, "Case required");
        if (testCase.getClass().getSuperclass() != root || !testCase.getClass().isAnnotationPresent(CaseContract.class)) {
            throw new IllegalArgumentException("Case must directly extend the standard root and carry @CaseContract");
        }
        if (limit <= 0) throw new IllegalArgumentException("positive sample limit required");
    }
    private static void validateID(String id) {
        if (id == null || id.isBlank() || id.contains("/") || !id.matches("[A-Za-z0-9_.-]+")) {
            throw new IllegalArgumentException("Case ID must be one nonempty stable JUnit segment");
        }
    }
}
