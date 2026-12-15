package dev.rqgtest;

import java.util.List;

public record BatchResult(List<SampleResult> samples) {
    public BatchResult { samples = List.copyOf(samples); }
    public boolean passed() { return !samples.isEmpty() && samples.stream().allMatch(s -> s.status() == SampleResult.Status.PASS); }
}
