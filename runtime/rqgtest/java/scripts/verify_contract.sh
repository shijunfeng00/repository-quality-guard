#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
base="${TMPDIR:-/tmp}/rqgtest-java-contract-$$"
trap 'rm -rf "$base"' EXIT
mkdir -p "$base/classes" "$base/consumer"
find java/src/main/java -name '*.java' -print0 | xargs -0 javac --release 17 -d "$base/classes"
cp -R java/src/main/resources/. "$base/classes/"
jar --create --file "$base/rqgtest.jar" -C "$base/classes" .
javac --release 17 -cp "$base/rqgtest.jar" -processor dev.rqgtest.processor.CaseProcessor -d "$base/consumer" $(find java/fixtures/positive -name "*.java" ! -name "CheckRuntimeContract.java")
java -cp "$base/rqgtest.jar:$base/consumer" fixture.RunCases
java -cp "$base/rqgtest.jar:$base/consumer" fixture.BehaviorRefactorCases
javac --release 17 -proc:none -cp "$base/rqgtest.jar" -d "$base/consumer" java/fixtures/positive/CheckRuntimeContract.java
java -cp "$base/rqgtest.jar:$base/consumer" fixture.CheckRuntimeContract
for file in java/fixtures/negative/*.java; do
  if javac --release 17 -cp "$base/rqgtest.jar" -processor dev.rqgtest.processor.CaseProcessor -d "$base/consumer" "$file" >"$base/negative.log" 2>&1; then
    echo "Expected compile failure, got success: $file"; exit 1
  fi
  echo "Expected javac failure: $(basename "$file")"
done
