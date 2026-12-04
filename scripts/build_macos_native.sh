#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST_DIR="${PMT_DIST_DIR:-$ROOT/dist}"
RELEASE_DIR="${PMT_RELEASE_DIR:-$ROOT/release}"
BUILD_DIR="${PMT_NATIVE_BUILD_DIR:-${TMPDIR:-/tmp}/pmt-native-build}"
PYTHON_BIN="${PMT_PYTHON_BIN:-}"

if [ -z "$PYTHON_BIN" ]; then
  if [ -x "$ROOT/.venv/bin/python" ]; then
    PYTHON_BIN="$ROOT/.venv/bin/python"
  elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
  else
    echo "Personal Media Tracker: Python 3 is required to build the native macOS core." >&2
    exit 1
  fi
fi

if [ "$(uname -s)" != "Darwin" ] || [ "$(uname -m)" != "arm64" ]; then
  echo "Personal Media Tracker: native macOS arm64 build requires Apple Silicon macOS." >&2
  exit 1
fi

VERSION="$("$PYTHON_BIN" -c 'import pathlib, re; text = pathlib.Path("'"$ROOT"'/src/watchtracker/__init__.py").read_text(encoding="utf-8"); print(re.search(r"^__version__ = \"([^\"]+)\"$", text, re.M).group(1))')"
APP_NAME="Personal Media Tracker"
APP_BUNDLE="$DIST_DIR/$APP_NAME.app"
SIGN_IDENTITY="${MACOS_SIGN_IDENTITY:-}"

echo "Building $APP_NAME $VERSION (native macOS-arm64)..."
mkdir -p "$BUILD_DIR" "$DIST_DIR" "$RELEASE_DIR"

CLANG_CACHE="${CLANG_MODULE_CACHE_PATH:-/tmp/pmt-clang-cache}"
mkdir -p "$CLANG_CACHE"
export PYINSTALLER_CONFIG_DIR="${PYINSTALLER_CONFIG_DIR:-$BUILD_DIR/pyinstaller-config}"
mkdir -p "$PYINSTALLER_CONFIG_DIR"

"$PYTHON_BIN" "$ROOT/scripts/build_icons.py"

"$PYTHON_BIN" -m PyInstaller "$ROOT/packaging/native-core.spec" \
  --noconfirm \
  --clean \
  --distpath "$BUILD_DIR/pyinstaller-dist" \
  --workpath "$BUILD_DIR/pyinstaller-work"

CLANG_MODULE_CACHE_PATH="$CLANG_CACHE" swift build \
  -c release \
  --arch arm64 \
  --disable-sandbox \
  --package-path "$ROOT/native/macos" \
  --scratch-path "$BUILD_DIR/swift-build"

SWIFT_BIN="$BUILD_DIR/swift-build/arm64-apple-macosx/release/PMTHost"
if [ ! -x "$SWIFT_BIN" ]; then
  SWIFT_BIN="$(find "$BUILD_DIR/swift-build" -type f -name PMTHost -perm -111 | head -n 1)"
fi
if [ ! -x "$SWIFT_BIN" ]; then
  echo "Personal Media Tracker: compiled PMTHost release binary not found." >&2
  exit 1
fi

rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS" \
         "$APP_BUNDLE/Contents/Resources"

cp "$SWIFT_BIN" "$APP_BUNDLE/Contents/MacOS/$APP_NAME"
chmod 755 "$APP_BUNDLE/Contents/MacOS/$APP_NAME"
ditto "$BUILD_DIR/pyinstaller-dist/pmt-core" "$APP_BUNDLE/Contents/Resources/pmt-core"
cp "$ROOT/packaging/icons/watchtracker.icns" "$APP_BUNDLE/Contents/Resources/watchtracker.icns"
printf 'APPL????' > "$APP_BUNDLE/Contents/PkgInfo"

cat > "$APP_BUNDLE/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDevelopmentRegion</key>
	<string>en</string>
	<key>CFBundleDisplayName</key>
	<string>$APP_NAME</string>
	<key>CFBundleExecutable</key>
	<string>$APP_NAME</string>
	<key>CFBundleIconFile</key>
	<string>watchtracker.icns</string>
	<key>CFBundleIdentifier</key>
	<string>com.personalmediatracker.app</string>
	<key>CFBundleInfoDictionaryVersion</key>
	<string>6.0</string>
	<key>CFBundleName</key>
	<string>$APP_NAME</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>$VERSION</string>
	<key>CFBundleVersion</key>
	<string>$VERSION</string>
	<key>LSMinimumSystemVersion</key>
	<string>12.0</string>
	<key>NSHighResolutionCapable</key>
	<true/>
	<key>NSAppTransportSecurity</key>
	<dict>
		<key>NSAllowsLocalNetworking</key>
		<true/>
	</dict>
</dict>
</plist>
PLIST

"$PYTHON_BIN" "$ROOT/scripts/verify_standard_distribution.py" "$APP_BUNDLE"

sign_macho() {
  local target="$1"
  if [ -n "$SIGN_IDENTITY" ]; then
    codesign --force --options runtime --timestamp --sign "$SIGN_IDENTITY" "$target"
  else
    codesign --force --sign - "$target"
  fi
}

echo "Applying inside-out macOS code signatures..."
while IFS= read -r -d '' file_path; do
  if file -b "$file_path" | grep -q "Mach-O"; then
    sign_macho "$file_path"
  fi
done < <(find "$APP_BUNDLE/Contents/Resources/pmt-core" -type f -print0)

sign_macho "$APP_BUNDLE/Contents/Resources/pmt-core/pmt-core"
sign_macho "$APP_BUNDLE/Contents/MacOS/$APP_NAME"
sign_macho "$APP_BUNDLE"
codesign --verify --deep --strict --verbose=2 "$APP_BUNDLE"

ZIP_OUT="$RELEASE_DIR/Personal-Media-Tracker-v${VERSION}-macOS-arm64.zip"
DMG_OUT="$RELEASE_DIR/Personal-Media-Tracker-v${VERSION}-macOS-arm64.dmg"

if [ "${PMT_SKIP_ARCHIVE:-0}" != "1" ]; then
  rm -f "$ZIP_OUT"
  ditto -c -k --sequesterRsrc --keepParent "$APP_BUNDLE" "$ZIP_OUT"
  if [ "${PMT_SKIP_DMG:-0}" != "1" ]; then
    rm -f "$DMG_OUT"
    DMG_STAGE="$BUILD_DIR/dmg-stage"
    rm -rf "$DMG_STAGE"
    mkdir -p "$DMG_STAGE"
    ditto "$APP_BUNDLE" "$DMG_STAGE/$APP_NAME.app"
    ln -s /Applications "$DMG_STAGE/Applications"
    hdiutil create -volname "$APP_NAME" -srcfolder "$DMG_STAGE" -ov -format UDZO "$DMG_OUT"
    (
      cd "$RELEASE_DIR"
      shasum -a 256 "Personal-Media-Tracker-v${VERSION}-macOS-arm64.zip" "Personal-Media-Tracker-v${VERSION}-macOS-arm64.dmg" > SHA256SUMS.txt
    )
  else
    (
      cd "$RELEASE_DIR"
      shasum -a 256 "Personal-Media-Tracker-v${VERSION}-macOS-arm64.zip" > SHA256SUMS.txt
    )
  fi
fi

echo "Built bundle: $APP_BUNDLE"
