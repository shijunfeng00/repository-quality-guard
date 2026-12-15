package dev.rqgtest;

/** One observable outcome; failures are never silently dropped. */
public record SampleResult(String id, Status status, String detail) {
    public enum Status { PASS, FAIL, INVALID }
    public SampleResult { java.util.Objects.requireNonNull(id); java.util.Objects.requireNonNull(status); java.util.Objects.requireNonNull(detail); }
}
