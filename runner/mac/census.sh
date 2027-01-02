#!/bin/bash
# A macOS census by hand on the appliance, as the workflow's Mac leg runs it
# (STXlib .github/workflows/macos-census.yml, leg 1), under the census account.
#
#   sudo bash runner/mac/census.sh --out DIR [--stxlib URL|DIR] [--ref REF] [--log FILE]
#
#   --out DIR      where the outputs go (made if missing, owned by the operator)
#   --stxlib       the STXlib to census: a remote (default
#                  https://github.com/malkuth-software/stxlib.git) or a local
#                  checkout, whose commits are cloned (not its working tree)
#   --ref REF      the commit, branch or tag (default main)
#   --log FILE     keep the full log there (it can quote SDK headers: it stays
#                  on this Mac); without it the full log is deleted with the rest
#
# As gfcensus, in a private work folder under its home: clone STXlib, fetch
# the sources its tools/macos_api/sources.json pins (fetch_sources.py, with
# STXMAC_SOURCE_<NAME> pointing the scan at them), then test_tools, scan,
# generate, generate --check and the native facts for arm64 and x86_64. Only
# fixed paths are copied out:
#   DIR/roots.txt                     tools/macos_api/roots.txt
#   DIR/api/                          src/hosted/macos/api/
#   DIR/facts-native-arm64.txt, DIR/facts-native-x86_64.txt
# The work folder, the AST dumps and trial compiles in it included, is deleted
# afterwards, as is everything the census account left elsewhere.
#
# The census slot is stopped for the run (an idle registration is dropped) and
# started again afterwards; a census job in progress refuses the run. The run
# takes the appliance's job lock, so it waits for a package job to finish.
# To commit the result: copy DIR/roots.txt and DIR/api/ into an STXlib checkout
# at the same commit (README.md, "A census by hand").
set -euo pipefail

account=gfcensus
lib=/usr/local/lib/gf-runner
toolcache=/usr/local/gf-toolcache
llvm_bin=/opt/homebrew/opt/llvm@23/bin
label=gf-mac-runner.census
plist=/Library/LaunchDaemons/$label.plist

out=""
stxlib=https://github.com/malkuth-software/stxlib.git
ref=main
log=""
while [ $# -gt 0 ]; do
  case "$1" in
    --out) out=$2; shift 2 ;;
    --stxlib) stxlib=$2; shift 2 ;;
    --ref) ref=$2; shift 2 ;;
    --log) log=$2; shift 2 ;;
    *) echo "census: unknown argument $1" >&2; exit 2 ;;
  esac
done
die() { printf 'census: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
[ -n "$out" ] || die "--out DIR: where the outputs go"
operator=${SUDO_USER:-root}
id -u "$account" >/dev/null 2>&1 || die "no account $account: run bootstrap.sh first"
[ -x "$llvm_bin/clang" ] || die "no LLVM 23 at $llvm_bin"
python_bin=$(ls -d "$toolcache"/Python/3.12.*/arm64/bin 2>/dev/null | tail -1 || true)
[ -n "$python_bin" ] && [ -x "$python_bin/python3" ] || die "no Python 3.12 in $toolcache: run bootstrap.sh first"
home=/Users/$account
uid=$(id -u "$account")

# The census slot: stopped while this runs, started again after.
restart_slot=no
if launchctl print "system/$label" >/dev/null 2>&1; then
  if compgen -G "$home/job/runner/_diag/Worker_*.log" >/dev/null; then
    die "a census job is running on this Mac; try again when it ends"
  fi
  launchctl bootout "system/$label"
  restart_slot=yes
fi

work=$home/census-$(date +%Y%m%d%H%M%S)
holder=""
finish() {
  local rc=$?
  [ -z "$holder" ] || kill "$holder" 2>/dev/null || true
  pkill -KILL -u "$uid" >/dev/null 2>&1 || true
  rm -rf "$work"
  find /private/tmp /private/var/tmp -xdev -mindepth 1 -maxdepth 1 -user "$uid" -exec rm -rf {} + 2>/dev/null || true
  if [ "$restart_slot" = yes ]; then launchctl bootstrap system "$plist" || echo "census: start the slot again: sudo launchctl bootstrap system $plist" >&2; fi
  exit "$rc"
}
trap finish EXIT

# The appliance's job lock (gf-mac-job-lock.sh), held until this script ends.
held=$(mktemp -u "/private/var/run/gf-census-lock.XXXXXX")
echo "census: waiting for the job lock"
/usr/bin/python3 -I -c '
import fcntl, signal, sys
lock = open(sys.argv[1], "rb")
fcntl.flock(lock, fcntl.LOCK_EX)
open(sys.argv[2], "w").close()
while True:
    signal.pause()
' "$lib/job.lock" "$held" >/dev/null 2>&1 &
holder=$!
while [ ! -e "$held" ]; do kill -0 "$holder" 2>/dev/null || die "the lock holder exited"; sleep 2; done
rm -f "$held"

install -d -o "$account" -g "$(id -gn "$account")" -m 0700 "$work" "$work/home" "$work/tmp" "$work/facts"
if [ -d "$stxlib" ]; then
  # A local checkout: its commits, read as root, handed to the census account.
  git -c safe.directory='*' clone --quiet --no-local "$stxlib" "$work/stxlib"
  chown -R "$account:$(id -gn "$account")" "$work/stxlib"
  source_args=()
else
  source_args=("$stxlib")
fi

# The census, as the census account, under the appliance's fence (job.sb,
# with the account's home as its one open home), with its home, temporary folder
# and caches inside the work folder.
cat > "$work/census-steps.sh" <<'STEPS'
set -eu
work=$1; ref=$2; remote=${3:-}
cd "$work"
[ -z "$remote" ] || git clone --quiet "$remote" stxlib
git -C stxlib -c advice.detachedHead=false checkout --quiet --detach "$ref"
python3 -I stxlib/tools/macos_api/fetch_sources.py --into "$work/sources" --env "$work/sources.env" > /dev/null
set -a; . "$work/sources.env"; set +a
cd stxlib
echo "== test_tools"; python3 -I tools/macos_api/test_tools.py
echo "== scan"; python3 -I tools/macos_api/scan.py
echo "== generate"; python3 -I tools/macos_api/generate.py --work "$work/generate"
echo "== generate --check"; python3 -I tools/macos_api/generate.py --check --work "$work/generate"
echo "== facts"
sh tools/macos_api/facts_check.sh native arm64 "$work/facts/facts-native-arm64.txt"
sh tools/macos_api/facts_check.sh native x86_64 "$work/facts/facts-native-x86_64.txt"
STEPS
chown "$account" "$work/census-steps.sh"

echo "census: $stxlib at $ref, as $account in $work"
rc=0
/usr/bin/sudo -u "$account" -H /usr/bin/env -i HOME="$work/home" TMPDIR="$work/tmp/" LANG=en_US.UTF-8 \
  PATH="$python_bin:/usr/bin:/bin:/usr/sbin:/sbin" STXMAC_LLVM_BIN="$llvm_bin" \
  /usr/bin/sandbox-exec -D HOME="$home" -f "$lib/job.sb" /bin/bash "$work/census-steps.sh" "$work" "$ref" ${source_args[@]+"${source_args[@]}"} > "$work/census.log" 2>&1 || rc=$?
# Only the steps and the tools' own status lines: a compiler diagnostic can quote SDK text.
grep -E '^(== |scan: |generate: |differs: |not generated: |facts_check: |Ran |OK|FAILED)' "$work/census.log" || true
if [ -n "$log" ]; then
  install -o "$operator" -m 0600 "$work/census.log" "$log"
  echo "census: full log in $log (it stays on this Mac)"
fi
[ "$rc" -eq 0 ] || die "the census failed (rc $rc)${log:+; see $log}"

install -d -o "$operator" -m 0755 "$out"
rm -rf "$out/api"
install -o "$operator" -m 0644 "$work/stxlib/tools/macos_api/roots.txt" "$out/roots.txt"
ditto "$work/stxlib/src/hosted/macos/api" "$out/api"
install -o "$operator" -m 0644 "$work/facts/facts-native-arm64.txt" "$work/facts/facts-native-x86_64.txt" "$out/"
chown -R "$operator" "$out/api"
echo "census: roots.txt, api/ and the native facts are in $out"
