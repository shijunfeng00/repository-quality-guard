package dev.rqgtest;

import java.util.Objects;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.ExecutionException;

/**
 * Type-safe JDK-only bridge from asynchronous production functions to a Case.
 * TestUnit still owns execution, expectations and ordering; no test is scheduled
 * by this bridge, and every stateful step finishes before the next one starts.
 */
public final class AsyncEntrypoint {
    private AsyncEntrypoint() {}

    public static <I,O> TestCase.CheckedFunction<I,O> normal(
        TestCase.CheckedFunction<I,? extends CompletionStage<O>> function) {
        Objects.requireNonNull(function, "async production function");
        return input -> await(function.apply(input));
    }

    public static <S,I,O> StatefulTestCase.Operation<S,I,O> stateful(
        StatefulTestCase.Operation<S,I,? extends CompletionStage<O>> operation) {
        Objects.requireNonNull(operation, "async state operation");
        return (receiver, input) -> await(operation.apply(receiver, input));
    }

    private static <T> T await(CompletionStage<T> stage) throws Exception {
        try {
            return Objects.requireNonNull(stage, "async production result").toCompletableFuture().get();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw interrupted;
        } catch (ExecutionException wrapped) {
            Throwable cause = wrapped.getCause();
            if (cause instanceof Exception error) throw error;
            if (cause instanceof Error error) throw error;
            throw new IllegalStateException("production failure with non-Exception cause", cause);
        }
    }
}
