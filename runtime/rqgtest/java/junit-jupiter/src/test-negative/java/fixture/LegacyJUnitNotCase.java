package fixture;

import dev.rqgtest.junit.JupiterCases;
import org.junit.jupiter.api.Test;

/** Native JUnit @Test methods do NOT satisfy the required rqgtest Case contract. */
public final class LegacyJUnitNotCase {
    @Test public void plainJUnitTest() { }
    public static void invalidRegistration() {
        JupiterCases.normal("wrong", new LegacyJUnitNotCase(), 10);
    }
}
