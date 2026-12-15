#!/usr/bin/env bash
# Real Jupiter verification only. Requires the actual console-standalone JAR.
set -euo pipefail
cd "$(dirname "$0")/../.."
jar_path="${RQGTEST_JUNIT_STANDALONE:-}"
if [[ -z "$jar_path" || ! -f "$jar_path" ]]; then
  echo 'JUNIT_UNAVAILABLE: set RQGTEST_JUNIT_STANDALONE to a real junit-platform-console-standalone-1.11.4.jar' >&2
  exit 78
fi
if ! jar tf "$jar_path" | grep '^org/junit/jupiter/engine/JupiterTestEngine.class$' > /dev/null; then
  echo 'INVALID_JUNIT_BUNDLE: Jupiter Engine absent; refusing fabricated adapter success' >&2
  exit 78
fi
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/core" "$work/consumer"
find java/src/main/java -name '*.java' -print0 | xargs -0 javac --release 17 -proc:none -d "$work/core"
cp -R java/src/main/resources/. "$work/core/"
jar --create --file "$work/core.jar" -C "$work/core" .
javac --release 17 -cp "$work/core.jar:$jar_path" \
  -processor dev.rqgtest.processor.CaseProcessor -d "$work/consumer" \
  java/junit-jupiter/src/main/java/dev/rqgtest/junit/JupiterCases.java \
  java/junit-jupiter/src/test/java/fixture/NativeCaseTest.java
classpath="$work/consumer:$work/core.jar"
java -jar "$jar_path" execute --class-path "$classpath" \
  --select-class fixture.NativeCaseTest --exclude-tag negative-rqgtest \
  --disable-banner --disable-ansi-colors > "$work/positive.log"
grep -q '0 tests failed' "$work/positive.log"
grep -Eq '[[:space:]]*3 tests successful' "$work/positive.log"
# A plain @Test class is NOT a rqgtest Case: an adapter registration attempt
# must be rejected by javac rather than silently admitted to TestUnit.
if javac --release 17 -cp "$work/core.jar:$work/consumer:$jar_path" -d "$work/consumer" \
  java/junit-jupiter/src/test-negative/java/fixture/LegacyJUnitNotCase.java > "$work/legacy-reject.log" 2>&1; then
    echo 'Normal JUnit @Test was incorrectly admitted as rqgtest Case' >&2
    exit 1
fi
grep -q 'cannot be applied' "$work/legacy-reject.log"
if java -jar "$jar_path" execute --class-path "$classpath" \
  --select-class fixture.NativeCaseTest --include-tag negative-rqgtest \
  --disable-banner --disable-ansi-colors > "$work/negative.log" 2>&1; then
    echo 'Expected native Jupiter Oracle failure but got PASS' >&2
    exit 1
fi
grep -q 'wrong_oracle' "$work/negative.log"
grep -q '1 tests failed' "$work/negative.log"
if [[ -n "${RQGTEST_JUNIT_EVIDENCE_DIR:-}" ]]; then
  mkdir -p "$RQGTEST_JUNIT_EVIDENCE_DIR"
  cp "$work/positive.log" "$RQGTEST_JUNIT_EVIDENCE_DIR/positive.log"
  cp "$work/negative.log" "$RQGTEST_JUNIT_EVIDENCE_DIR/negative.log"
  cp "$work/legacy-reject.log" "$RQGTEST_JUNIT_EVIDENCE_DIR/legacy-reject.log"
fi
echo 'Real JUnit Jupiter: normal/stateful/async PASS, broken Oracle native FAIL, plain JUnit compile rejection, discovery and exit codes VERIFIED'
