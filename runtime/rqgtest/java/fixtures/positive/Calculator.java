package fixture;
public final class Calculator {
    private Calculator() {}
    public static int add(int x) { return x + 5; }
    public static class Counter implements AutoCloseable {
        private int current;
        public int next(int increment) { current += increment; return current; }
        public void close() {}
    }
}
