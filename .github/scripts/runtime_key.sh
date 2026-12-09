#!/bin/sh
# The runtime cache's key and path for bootstrap.yml's runtime and proof
# jobs, from the harness whose runtime scripts the bootstrap runs:
#   runtime_key.sh SCRIPTS WORKSPACE_PREFIX
# prints pinned=, key= and path= lines (path under WORKSPACE_PREFIX). A
# harness with harness/pinned_runtime.py names only what goes into the
# runtime (its ci action: the pinned release's asset, else the recipe and,
# on Linux, the C library version). An older pinned harness keeps the key
# it had: its runtime scripts' content (and on Linux the runner image). A
# pinned harness older than the static Linux runtime prints nothing on
# Linux: nothing to build. REBUILD=true adds the run's id to a macOS key.
set -eu
scripts=$1
prefix=$2
if [ -f "$scripts/pinned_runtime.py" ]; then
  output=$(python3 -B "$scripts/pinned_runtime.py" ci --workspace-prefix "$prefix")
  printf '%s\n' "$output" | grep -E '^(pinned|path)='
  key=$(printf '%s\n' "$output" | sed -n 's/^key=//p')
elif [ "$(uname -s)" = Darwin ]; then
  digest=$(cat "$scripts/build_macos_runtimes.py" "$scripts/macos_runtime_manifest.py" | shasum -a 256 | cut -c1-16)
  key="bootstrap-macos-runtime-v2-$digest"
  echo "pinned=false"
  echo "path=$prefix/.build/toolchain/llvm-23.1.7-macos14"
elif [ -f "$scripts/build_linux_runtimes.py" ]; then
  digest=$(cat "$scripts/build_linux_runtimes.py" "$scripts/linux_runtime_manifest.py" | shasum -a 256 | cut -c1-16)
  key="bootstrap-linux-runtime-v2-$RUNNER_ARCH-$ImageOS-$ImageVersion-$digest"
  echo "pinned=false"
  echo "path=$prefix/.build/toolchain/$(python3 -B "$scripts/linux_runtime_manifest.py" --directory-name)"
else
  exit 0
fi
if [ "${REBUILD:-false}" = true ] && [ "$(uname -s)" = Darwin ]; then key="$key-run$GITHUB_RUN_ID"; fi
echo "key=$key"
