#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEVELOPER_PATH="${DEVELOPER_DIR:-$(xcode-select -p)}"
TEST_FRAMEWORKS="$DEVELOPER_PATH/Library/Developer/Frameworks"
TEST_FLAGS=(--disable-xctest --enable-swift-testing --package-path "$ROOT/native/macos")
if [ -d "$TEST_FRAMEWORKS/Testing.framework" ]; then
  # Command Line Tools need these flags on SwiftPM's generated test runner too;
  # target-only flags compile tests but can silently execute an empty runner.
  TEST_FLAGS+=(
    -Xswiftc -F -Xswiftc "$TEST_FRAMEWORKS"
    -Xlinker -F -Xlinker "$TEST_FRAMEWORKS"
    -Xlinker -framework -Xlinker Testing
    -Xlinker -rpath -Xlinker "$TEST_FRAMEWORKS"
    -Xlinker -rpath -Xlinker "$DEVELOPER_PATH/Library/Developer/usr/lib"
  )
fi
TEST_LOG="$(mktemp -t pmt-native-tests.XXXXXX)"
trap 'rm -f "$TEST_LOG"' EXIT
swift test "${TEST_FLAGS[@]}" "$@" 2>&1 | tee "$TEST_LOG"
if ! grep -Eq 'Test run with [1-9][0-9]* tests? .*passed' "$TEST_LOG"; then
  echo "Native tests did not report any executed tests; refusing an empty success." >&2
  exit 1
fi
