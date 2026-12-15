# Java · Native Case (development)

The Java 17+ implementation lives in `java/`. Its public entry points are
`dev.rqgtest.TestCase`, `dev.rqgtest.StatefulTestCase`, `dev.rqgtest.TestUnit`
and `@CaseContract`. Ordinary Case methods receive typed values rather than
`Object[]` or untyped test arguments. For multiple input values use a Java
record as the typed `I`.

Build and test the independent JDK-only SDK:

```sh
java/scripts/verify_contract.sh
```

The script runs real ordinary/stateful consumer Cases and compiler-failure
fixtures. Importing the JAR without its annotation processor only gives
runtime checks, **not** equivalent compile-time enforcement. Maven/Gradle and
JUnit Jupiter are subsequent work; this is not a released artifact.
