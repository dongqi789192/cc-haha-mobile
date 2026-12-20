#!/usr/bin/env bash
# Build the Android APK that can run cc-haha locally on the phone.
#
#   mobile/runtime/build-apk.sh                     # arm64-v8a release
#   mobile/runtime/build-apk.sh --skip-runtime      # reuse runtime/out/<abi>
#   mobile/runtime/build-apk.sh --rebuild-runtime   # force rebuilding rootfs
#   mobile/runtime/build-apk.sh --abi x86_64        # emulator build
#
# Requires JDK + Android SDK (ANDROID_HOME / ANDROID_SDK_ROOT), Bun, python3.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mobile_dir="$(cd "$script_dir/.." && pwd)"
abi="${CC_HAHA_LOCAL_RUNTIME_ABI:-arm64-v8a}"
skip_runtime=0
force_runtime=0
variant="Release"
assemble_task=":app:assembleRelease"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --abi)
      if [[ $# -lt 2 ]]; then
        echo "[cc-haha apk] --abi requires arm64-v8a or x86_64" >&2
        exit 1
      fi
      abi="$2"
      shift 2
      ;;
    --abi=*)
      abi="${1#--abi=}"
      shift
      ;;
    --skip-runtime)
      skip_runtime=1
      shift
      ;;
    --rebuild-runtime)
      force_runtime=1
      shift
      ;;
    --debug)
      variant="Debug"
      assemble_task=":app:assembleDebug"
      shift
      ;;
    -h|--help)
      sed -n '2,9p' "$0"
      exit 0
      ;;
    *)
      echo "[cc-haha apk] unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [[ "$abi" != "arm64-v8a" && "$abi" != "x86_64" ]]; then
  echo "[cc-haha apk] unsupported ABI: $abi (use arm64-v8a or x86_64)" >&2
  exit 1
fi

bun_bin="${BUN:-$(command -v bun || true)}"
cached_bun="$script_dir/.cache/bun/1.4.3/host/bun"
if [[ -x "$cached_bun" ]]; then
  bun_bin="$cached_bun"
fi
if [[ -z "$bun_bin" || ! -x "$bun_bin" ]]; then
  echo "[cc-haha apk] Bun is required (or run runtime/build-runtime.sh once to cache Bun 1.4.3)" >&2
  exit 1
fi

runtime_dir="$script_dir/out/$abi"
manifest="$runtime_dir/assets/runtime/manifest.json"
if [[ "$force_runtime" == 1 || ! -f "$manifest" ]]; then
  if [[ "$skip_runtime" == 1 ]]; then
    echo "[cc-haha apk] runtime missing for $abi: $manifest" >&2
    exit 1
  fi
  bash "$script_dir/build-runtime.sh" "$abi"
fi

cd "$mobile_dir"
if [[ ! -d node_modules ]]; then
  echo "[cc-haha apk] installing mobile dependencies"
  "$bun_bin" install --frozen-lockfile
fi

if ! command -v java >/dev/null 2>&1; then
  echo "[cc-haha apk] Java (JDK 17+) is required to build the APK" >&2
  exit 1
fi
if [[ -z "${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}" && ! -f "$mobile_dir/android/local.properties" ]]; then
  echo "[cc-haha apk] Android SDK not found; set ANDROID_HOME or ANDROID_SDK_ROOT" >&2
  exit 1
fi

# expo-constants evaluates app.config.ts again inside Gradle to embed `extra`,
# so the local-runtime flag must stay exported for both prebuild and Gradle.
export CC_HAHA_LOCAL_RUNTIME=1
export CC_HAHA_LOCAL_RUNTIME_ABI="$abi"

echo "[cc-haha apk] expo prebuild ($abi)"
"$bun_bin" x expo prebuild --platform android --clean --no-install

echo "[cc-haha apk] gradle $assemble_task"
./android/gradlew -p android "$assemble_task" \
  "-PreactNativeArchitectures=$abi" \
  '-Dorg.gradle.jvmargs=-Xmx4096m -XX:MaxMetaspaceSize=1536m' \
  --max-workers=4

apk_dir="$mobile_dir/android/app/build/outputs/apk/${variant,,}"
apk="$(find "$apk_dir" -maxdepth 1 -name '*.apk' -print 2>/dev/null | head -1 || true)"
if [[ -n "$apk" ]]; then
  echo "[cc-haha apk] built: $apk"
else
  echo "[cc-haha apk] Gradle finished; check $apk_dir" >&2
fi
