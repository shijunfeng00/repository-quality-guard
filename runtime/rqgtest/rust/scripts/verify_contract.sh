#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
# Compile the SDK once. Verify the compiler rejects every negative fixture; not grep simulated checks.
cargo build --offline --manifest-path "$root/Cargo.toml" --quiet
output="$(find "$root/target/debug/deps" -maxdepth 1 -type f -name 'librqgtest-*.rlib' -print -quit)"
if [ -z "$output" ]; then echo "missing compiled crate" >&2; exit 2; fi
count=0
for fixture in "$root"/fixtures/compile_fail/*.rs; do
  tmp="$(mktemp)"
  if rustc --edition=2021 --test --crate-name contract_negative \
    -L dependency="$root/target/debug/deps" --extern "rqgtest=$output" \
    "$fixture" --emit=metadata -o "$tmp" > "$tmp.log" 2>&1; then
      echo "unexpected compiler success: $fixture" >&2
      rm -f "$tmp" "$tmp.log"
      exit 1
  fi
  count=$((count+1))
  rm -f "$tmp" "$tmp.log"
done
echo "rustc compile-fail: $count/$count correctly rejected"
