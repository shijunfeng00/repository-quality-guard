package fixture;

public final class ArithmeticProduction {
    private ArithmeticProduction() {}
    private static int internalAdd(int value) { return value + 1; }
    private static int refactored(int value) { int intermediate = value + 2; return intermediate - 1; }
    public static int addOne(int value) { return internalAdd(value); }
    public static int addOneBroken(int value) { return value + 2; }
    public static int addOneRefactored(int value) { return refactored(value); }
}
