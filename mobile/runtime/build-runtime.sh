#!/usr/bin/env bash
# Build the phone-local cc-haha runtime (Ubuntu Base + Bun + cc-haha + proot).
#
#   mobile/runtime/build-runtime.sh                 # arm64-v8a
#   mobile/runtime/build-runtime.sh arm64-v8a
#   mobile/runtime/build-runtime.sh x86_64
#   CC_HAHA_RUNTIME_PACKAGES="" mobile/runtime/build-runtime.sh   # skip git/tzdata
#
# Outputs live in mobile/runtime/out/<abi>/ and are consumed by
# mobile/plugins/withLocalRuntime.js and modules/cchaha-local-runtime.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[cc-haha runtime] python3 is required" >&2
  exit 1
fi

exec python3 "$script_dir/lib/build_runtime.py" "$@"
