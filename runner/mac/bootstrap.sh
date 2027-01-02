#!/bin/bash
# Bootstrap a GUI.Forms macOS appliance: a Mac that runs only two kinds of CI
# job, packaging (unpack what the Linux build host built, run it, strip, sign
# ad hoc, package) and STXlib's macOS census. README.md is the operator's
# reference.
#
# On macOS 15 or later (arm64), with the Command Line Tools and the macOS 15
# SDK, from a clone of template_harness, as an administrator:
#
#   sudo bash runner/mac/bootstrap.sh              install; enable the slots once
#                                                  the secrets are in place
#   sudo bash runner/mac/bootstrap.sh --check      report what lets a job account
#                                                  read other accounts' files
#   sudo bash runner/mac/bootstrap.sh --harden [--yes] [--owner USER]
#                                                  report, then fix it
#
# The install creates or checks:
#   - the standard accounts gfpkg and gfcensus: not administrators, no password
#     (no login), no shell, hidden, not in the SSH or Screen Sharing groups,
#     each with a private group and a home under /Users on the internal disk,
#     mode 0700;
#   - /Library/Application Support/gf-runner/ (root:wheel, 0700) for app.env
#     (0600) and app.pem (0400), which the operator supplies;
#   - /usr/local/lib/gf-runner/: gf-jit.sh (../gf-jit.sh, shared with the NUC),
#     the job-started hook gf-mac-job-lock.sh, the job lock file (read-only), and
#     GitHub's actions-runner for osx-arm64, pinned by version and SHA-256,
#     read-only; gf-mac-runner-slot in /usr/local/bin;
#   - the tool cache /usr/local/gf-toolcache (read-only), holding the Python the
#     jobs' setup-python asks for, pinned by version and SHA-256: setup-python
#     installs a missing version with sudo, which no job account has; and
#     CMake, pinned the same way, for the jobs that run the NUC's ctest trees;
#   - the fence job.sb, the sandbox profile every job runs under;
#   - the launchd daemons gf-mac-runner.package and gf-mac-runner.census, one
#     slot per role, sharing one job at a time;
#
# It enables a slot only when app.env and app.pem exist, app.env names that
# role's labels and runner group, and the fence (job.sb) holds as that role's
# account. --check's findings are reported; the fence closes them to the jobs. Running it again is
# safe: every step checks before it changes anything.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
harness=$(cd "$here/../.." && pwd)

RUNNER_VERSION=2.339.0
RUNNER_SHA256=663c02b9a236af59c56083952e19e0e8a92db6118f6dd6bb57f65bb40085d1a0
# actions/python-versions' build, the one setup-python installs for 3.12 on
# macOS arm64 (3.12.10 is the last 3.12 release with a macOS build).
PYTHON_VERSION=3.12.10
PYTHON_RELEASE=3.12.10-14343898437
PYTHON_SHA256=4b313adc4862a77522d3a4761461015548fe065866f417e9d0a5ee3aa8a981eb
# Kitware's universal macOS build, the version the NUC builds with: the jobs
# that run what the NUC built call its ctest.
CMAKE_VERSION=4.2.3
CMAKE_SHA256=c2302d3e9c48daabee5ea7c4db4b2b93b989bcc89dae8b760880e00120641b5b

state="/Library/Application Support/gf-runner"
lib=/usr/local/lib/gf-runner
toolcache=/usr/local/gf-toolcache
llvm=/opt/homebrew/opt/llvm@23/bin
roles="package census"

mode=install
assume_yes=no
owner=${SUDO_USER:-}
while [ $# -gt 0 ]; do
  case "$1" in
    --check) mode=check; shift ;;
    --harden) mode=harden; shift ;;
    --yes) assume_yes=yes; shift ;;
    --owner) owner=$2; shift 2 ;;
    *) echo "bootstrap: unknown argument $1" >&2; exit 2 ;;
  esac
done

say() { printf '== %s\n' "$*"; }
die() { printf 'bootstrap: %s\n' "$*" >&2; exit 1; }
account_of() { case "$1" in package) echo gfpkg ;; census) echo gfcensus ;; esac; }

[ "$(uname -s)" = Darwin ] || die "this is the macOS appliance's bootstrap; the Linux build host's is ../nuc/bootstrap.sh"
[ "$(id -u)" = 0 ] || die "run it with sudo"

# ---- Hardening findings ---------------------------------------------------------------------------
# What would let a job account read or write another account's files:
#   - a volume mounted with ownership disabled ("Owners: Disabled", mount flag
#     noowners): every account sees every file on it as its own;
#   - a home under /Users readable or searchable by group or others (every
#     local account is in staff).
# The application firewall is the operator's choice: the runner makes only
# outbound connections and opens no port.

# noowner_volumes: the mount points with ownership disabled, one a line.
noowner_volumes() {
  mount | sed -n 's/^[^ ]* on \(.*\) (\([^()]*\))$/\1|\2/p' | while IFS='|' read -r point flags; do
    case ", $flags," in *", noowners,"*) printf '%s\n' "$point" ;; esac
  done
}
# open_homes: the homes under /Users with any group or other permission bit.
open_homes() {
  local dir mode
  for dir in /Users/*; do
    [ -d "$dir" ] && [ ! -L "$dir" ] || continue
    [ "$dir" != /Users/Shared ] || continue
    mode=$(stat -f %Lp "$dir")
    [ $((0$mode & 077)) -eq 0 ] || printf '%s %s\n' "$mode" "$dir"
  done
}

findings() {
  local count=0 line
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    echo "  volume with ownership disabled: $line"; count=$((count + 1))
  done < <(noowner_volumes)
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    echo "  home readable by other accounts: ${line#* } (mode ${line%% *})"; count=$((count + 1))
  done < <(open_homes)
  return $((count > 0))
}


harden() {
  local volumes homes vol dir answer top unknown
  volumes=$(noowner_volumes)
  homes=$(open_homes)
  # The owner's data first: what each change reaches, before anything changes.
  if [ -n "$volumes" ]; then
    say "volumes to enable ownership on, then chmod 700 (their top-level entries):"
    while IFS= read -r vol; do
      echo "  $vol"
      ls -1A "$vol" 2>/dev/null | sed 's/^/      /' || true
    done <<< "$volumes"
    echo "  Files written while ownership was off may be owned by _unknown (uid 99) once it is on;"
    echo "  this script lists them afterwards and changes no file's owner."
  fi
  if [ -n "$homes" ]; then
    say "homes to chmod 700 (other accounts lose read access to them, ~/Public included):"
    printf '%s\n' "$homes" | sed 's/^[0-7]* /  /'
  fi
  if [ -z "$volumes" ] && [ -z "$homes" ]; then
    say "nothing to harden"; return 0
  fi
  if [ "$assume_yes" != yes ]; then
    [ -t 0 ] || die "--harden changes the machine: run it at a terminal, or pass --yes"
    printf 'Proceed? [y/N] '; read -r answer
    case "$answer" in y|Y|yes) ;; *) die "nothing changed" ;; esac
  fi
  if [ -n "$volumes" ]; then
    [ -n "$owner" ] && id -u "$owner" >/dev/null 2>&1 || die "--owner USER: the account the volumes belong to"
    while IFS= read -r vol; do
      say "ownership on $vol"
      diskutil enableOwnership "$vol"
      top=$(stat -f %Su "$vol")
      if [ "$top" != "$owner" ]; then
        echo "  the volume's root directory is $top's; giving the directory itself (not its contents) to $owner"
        chown "$owner" "$vol"
      fi
      chmod 700 "$vol"
      unknown=$(find "$vol" -xdev -maxdepth 3 -uid 99 2>/dev/null | head -20)
      if [ -n "$unknown" ]; then
        echo "  owned by _unknown (uid 99), first 20 within three levels; give them back with"
        echo "  sudo chown -R $owner <path> where they are $owner's:"
        printf '%s\n' "$unknown" | sed 's/^/    /'
      fi
    done <<< "$volumes"
  fi
  if [ -n "$homes" ]; then
    printf '%s\n' "$homes" | sed 's/^[0-7]* //' | while IFS= read -r dir; do chmod 700 "$dir"; done
    say "homes set to 700"
  fi
  if findings; then say "hardened: --check finds nothing"; else die "findings remain (above)"; fi
}

case "$mode" in
  check)
    say "hardening findings"
    if findings; then echo "  none"; exit 0; else exit 1; fi
    ;;
  harden)
    harden
    exit 0
    ;;
esac

# ---- Install --------------------------------------------------------------------------------------

say "the system"
version=$(sw_vers -productVersion)
[ "${version%%.*}" -ge 15 ] || die "macOS $version: the appliance needs macOS 15 or later"
[ "$(uname -m)" = arm64 ] || die "the appliance is an arm64 Mac"
developer=$(xcode-select -p 2>/dev/null) || die "no developer tools: install the Command Line Tools (xcode-select --install)"
shopt -s nullglob
sdks=(/Library/Developer/CommandLineTools/SDKs/MacOSX15*.sdk "$developer"/Platforms/MacOSX.platform/Developer/SDKs/MacOSX15*.sdk)
shopt -u nullglob
[ "${#sdks[@]}" -gt 0 ] || die "no macOS 15 SDK (MacOSX15*.sdk) in the Command Line Tools or $developer"
echo "  macOS $version, developer tools $developer, SDK ${sdks[0]##*/}"
for tool in codesign pkgbuild ditto strip otool install_name_tool jq openssl curl git python3; do
  [ -x "/usr/bin/$tool" ] || die "/usr/bin/$tool is missing"
done
# The census needs LLVM 23 (tools/macos_api/PIN.json) and Rosetta 2, which
# runs its x86_64 facts programs.
census_tools=yes
if [ ! -x "$llvm/clang" ]; then
  census_tools=no
  echo "  no LLVM 23 at $llvm: the census slot stays off (an administrator runs brew install llvm@23)"
fi
if ! arch -x86_64 /usr/bin/true 2>/dev/null; then
  census_tools=no
  echo "  no Rosetta 2: the census slot stays off (softwareupdate --install-rosetta)"
fi

say "accounts gfpkg and gfcensus"
# free_id: the first number from 600 that is neither a user's id nor a group's.
free_id() {
  local used id=600
  used=$( { dscl . -list /Users UniqueID; dscl . -list /Groups PrimaryGroupID; } | awk '{print $2}' | sort -n | uniq)
  while printf '%s\n' "$used" | grep -qx "$id"; do id=$((id + 1)); done
  echo "$id"
}
make_account() {
  local name=$1 real=$2 id gid home group
  if ! dscl . -read "/Groups/$name" >/dev/null 2>&1; then
    id=$(free_id)
    dseditgroup -o create -i "$id" -r "$real" "$name"
  fi
  gid=$(dscl . -read "/Groups/$name" PrimaryGroupID | awk '{print $2}')
  if ! dscl . -read "/Users/$name" >/dev/null 2>&1; then
    id=$(free_id)
    dscl . -create "/Users/$name"
    dscl . -create "/Users/$name" UniqueID "$id"
    dscl . -create "/Users/$name" PrimaryGroupID "$gid"
    dscl . -create "/Users/$name" RealName "$real"
    dscl . -create "/Users/$name" NFSHomeDirectory "/Users/$name"
  fi
  # Checked every run: no shell, no password, no login, hidden.
  [ "$(dscl . -read "/Users/$name" UserShell 2>/dev/null | awk '{print $2}')" = /usr/bin/false ] ||
    dscl . -create "/Users/$name" UserShell /usr/bin/false
  [ "$(dscl . -read "/Users/$name" Passwd 2>/dev/null | awk '{print $2}')" = '*' ] ||
    dscl . -create "/Users/$name" Passwd '*'
  if dscl . -read "/Users/$name" AuthenticationAuthority >/dev/null 2>&1; then
    dscl . -delete "/Users/$name" AuthenticationAuthority
  fi
  [ "$(dscl . -read "/Users/$name" IsHidden 2>/dev/null | awk '{print $2}')" = 1 ] ||
    dscl . -create "/Users/$name" IsHidden 1
  [ "$(dscl . -read "/Users/$name" NFSHomeDirectory | sed 's/^NFSHomeDirectory: //')" = "/Users/$name" ] ||
    die "$name's home is not /Users/$name"
  for group in admin com.apple.access_ssh com.apple.access_screensharing; do
    if dseditgroup -o checkmember -m "$name" "$group" >/dev/null 2>&1; then
      dseditgroup -o edit -d "$name" -t user "$group"
      echo "  removed $name from $group"
    fi
  done
  home=/Users/$name
  [ -d "$home" ] || install -d -o "$name" -g "$name" -m 0700 "$home"
  [ "$(stat -f %Su:%Sg:%Lp "$home")" = "$name:$name:700" ] || { chown "$name:$name" "$home"; chmod 700 "$home"; }
  # The internal disk: the home and the Data volume are one device.
  [ "$(stat -f %d "$home")" = "$(stat -f %d /System/Volumes/Data)" ] || die "$home is not on the internal disk"
  echo "  $name: uid $(id -u "$name"), group $name, home $home (0700)"
}
make_account gfpkg "GUI.Forms package jobs"
make_account gfcensus "GUI.Forms census jobs"
if ! dseditgroup -o read com.apple.access_ssh >/dev/null 2>&1; then
  echo "  Remote Login is open to all users; the job accounts have no password, so none can log in"
fi

say "secrets directory $state"
install -d -o root -g wheel -m 0700 "$state"
[ ! -f "$state/app.env" ] || { chown root:wheel "$state/app.env"; chmod 0600 "$state/app.env"; }
[ ! -f "$state/app.pem" ] || { chown root:wheel "$state/app.pem"; chmod 0400 "$state/app.pem"; }

say "runner tools $lib"
install -d -o root -g wheel -m 0755 "$lib"
[ -d /usr/local/bin ] || install -d -o root -g wheel -m 0755 /usr/local/bin
install -o root -g wheel -m 0644 "$harness/runner/gf-jit.sh" "$lib/gf-jit.sh"
install -o root -g wheel -m 0755 "$here/gf-mac-job-lock.sh" "$lib/gf-mac-job-lock.sh"
# The runner takes a job-started hook only by a .sh, .ps1 or .js name.
rm -f "$lib/gf-mac-job-lock"
install -o root -g wheel -m 0444 "$here/job.sb" "$lib/job.sb"
install -o root -g wheel -m 0755 "$here/gf-mac-runner-slot" /usr/local/bin/gf-mac-runner-slot
[ -f "$lib/job.lock" ] || install -o root -g wheel -m 0444 /dev/null "$lib/job.lock"

say "actions-runner $RUNNER_VERSION (osx-arm64)"
runner_dir=$lib/actions-runner-$RUNNER_VERSION
if [ ! -x "$runner_dir/run.sh" ]; then
  download=$(mktemp -d)
  curl -fsSL -o "$download/runner.tar.gz" \
    "https://github.com/actions/runner/releases/download/v$RUNNER_VERSION/actions-runner-osx-arm64-$RUNNER_VERSION.tar.gz"
  echo "$RUNNER_SHA256  $download/runner.tar.gz" | shasum -a 256 -s -c - || die "actions-runner: SHA-256 mismatch"
  rm -rf "$runner_dir.new"
  install -d -m 0755 "$runner_dir.new"
  tar -xzf "$download/runner.tar.gz" -C "$runner_dir.new"
  rm -rf "$download"
  chown -R root:wheel "$runner_dir.new"
  chmod -R go-w "$runner_dir.new"
  mv "$runner_dir.new" "$runner_dir"
fi
ln -sfn "actions-runner-$RUNNER_VERSION" "$lib/actions-runner"

say "tool cache $toolcache (Python $PYTHON_VERSION)"
install -d -o root -g wheel -m 0755 "$toolcache"
if [ ! -f "$toolcache/Python/$PYTHON_VERSION/arm64.complete" ]; then
  download=$(mktemp -d)
  curl -fsSL -o "$download/python.tar.gz" \
    "https://github.com/actions/python-versions/releases/download/$PYTHON_RELEASE/python-$PYTHON_VERSION-darwin-arm64.tar.gz"
  echo "$PYTHON_SHA256  $download/python.tar.gz" | shasum -a 256 -s -c - || die "Python: SHA-256 mismatch"
  install -d "$download/python"
  tar -xzf "$download/python.tar.gz" -C "$download/python"
  # The build's own installer, as setup-python runs it, here as root.
  (cd "$download/python" && AGENT_TOOLSDIRECTORY="$toolcache" RUNNER_TOOL_CACHE="$toolcache" bash ./setup.sh)
  rm -rf "$download"
  [ -f "$toolcache/Python/$PYTHON_VERSION/arm64.complete" ] || die "Python $PYTHON_VERSION did not install into $toolcache"
fi
say "tool cache $toolcache (CMake $CMAKE_VERSION)"
cmake_dir=$toolcache/cmake/$CMAKE_VERSION
if [ ! -x "$cmake_dir/CMake.app/Contents/bin/ctest" ]; then
  download=$(mktemp -d)
  curl -fsSL -o "$download/cmake.tar.gz" \
    "https://github.com/Kitware/CMake/releases/download/v$CMAKE_VERSION/cmake-$CMAKE_VERSION-macos-universal.tar.gz"
  echo "$CMAKE_SHA256  $download/cmake.tar.gz" | shasum -a 256 -s -c - || die "CMake: SHA-256 mismatch"
  tar -xzf "$download/cmake.tar.gz" -C "$download"
  rm -rf "$cmake_dir"
  install -d -m 0755 "$toolcache/cmake"
  mv "$download/cmake-$CMAKE_VERSION-macos-universal" "$cmake_dir"
  rm -rf "$download"
  "$cmake_dir/CMake.app/Contents/bin/ctest" --version >/dev/null || die "CMake $CMAKE_VERSION does not run from $cmake_dir"
fi
# Nothing a job account can write: one job must not change what the next one runs.
framework=/Library/Frameworks/Python.framework/Versions/${PYTHON_VERSION%.*}
chown -R root:wheel "$toolcache"
chmod -R go-w "$toolcache"
# setup-python fixes the tool cache on macOS at GitHub's own runner path,
# /Users/runner/hostedtoolcache, whatever the runner says. Give it that path
# as a root-owned link to the read-only tool cache; /Users/runner is a plain
# folder, not an account, and the fence lets jobs read only this in it.
install -d -o root -g wheel -m 0755 /Users/runner
[ "$(readlink /Users/runner/hostedtoolcache 2>/dev/null)" = "$toolcache" ] || ln -sfn "$toolcache" /Users/runner/hostedtoolcache
[ ! -d "$framework" ] || { chown -R root:wheel "$framework"; chmod -R go-w "$framework"; }

# The fence (job.sb): every job runs under it, so a volume with ownership off
# or a home other accounts can read is closed to the job without changing the
# machine. Proved here, as each job account: its own home opens, and every
# other home and every volume is refused.
fence_holds() {
  local acct=$1 home=/Users/$1 path ok=yes
  fenced() { sudo -u "$acct" /usr/bin/sandbox-exec -D HOME="$home" -f "$lib/job.sb" "$@" >/dev/null 2>&1; }
  fenced /bin/ls "$home" || { echo "  fence: $acct cannot list its own home"; ok=no; }
  for path in /Users/* /Volumes/*; do
    [ "$path" != "$home" ] || continue
    # /Users/runner holds only setup-python's link to the tool cache (above).
    [ "$path" != /Users/runner ] || continue
    # /Volumes/<boot volume> links to /, which the job may read like any account.
    [ -d "$path" ] && [ ! -L "$path" ] || continue
    if fenced /bin/ls "$path"; then echo "  fence: $acct can list $path"; ok=no; fi
  done
  # The job lock, as the job-started hook takes it: the tool cache's Python
  # under the fence, locking the read-only lock file, then letting it go. It
  # does not wait: a running job holds the lock, and the fence let the call
  # through all the same.
  local err
  if ! err=$(sudo -u "$acct" /usr/bin/sandbox-exec -D HOME="$home" -f "$lib/job.sb" \
      "$job_python" -I -c '
import fcntl, sys
lock = open(sys.argv[1], "rb")
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    pass
' "$lib/job.lock" 2>&1); then
    echo "  fence: $acct cannot take the job lock: $err"; ok=no
  fi
  [ "$ok" = yes ]
}
job_python=$toolcache/Python/$PYTHON_VERSION/arm64/bin/python3
[ -x "$job_python" ] || die "no $job_python (the tool cache step above)"
say "hardening findings (reported; the fence closes them to jobs)"
findings && echo "  none" || true
say "the fence"
fence=yes
for role in $roles; do
  if fence_holds "$(account_of "$role")"; then echo "  $(account_of "$role"): every other home and every volume refused"; else fence=no; fi
done

say "runner slots"
secrets=no
running=""
[ -f "$state/app.env" ] && [ -f "$state/app.pem" ] && secrets=yes
for role in $roles; do
  plist=/Library/LaunchDaemons/gf-mac-runner.$role.plist
  sed "s/@ROLE@/$role/g" "$here/gf-mac-runner.plist" > "$plist.new"
  plutil -lint -s "$plist.new"
  if cmp -s "$plist.new" "$plist"; then rm -f "$plist.new"; else
    chown root:wheel "$plist.new"; chmod 0644 "$plist.new"; mv "$plist.new" "$plist"
  fi
  upper=$(printf %s "$role" | tr '[:lower:]' '[:upper:]')
  configured=no
  if [ "$secrets" = yes ]; then
    configured=$( . "$state/app.env"; labels=LABELS_$upper; group=RUNNER_GROUP_ID_$upper
      [ -n "${!labels:-}" ] && [ -n "${!group:-}" ] && echo yes || echo no)
  fi
  if launchctl print "system/gf-mac-runner.$role" >/dev/null 2>&1; then
    echo "  $role: running"
    running="$running system/gf-mac-runner.$role"
  elif [ "$secrets" = no ]; then
    echo "  $role: NOT enabled: put app.env and app.pem in $state (README.md), then run this again"
  elif [ "$configured" = no ]; then
    echo "  $role: NOT enabled: app.env names no LABELS_$upper and RUNNER_GROUP_ID_$upper"
  elif [ "$fence" = no ]; then
    echo "  $role: NOT enabled: the fence does not hold (above)"
  elif [ "$role" = census ] && [ "$census_tools" = no ]; then
    echo "  $role: NOT enabled: LLVM 23 or Rosetta 2 is missing (above)"
  else
    launchctl bootstrap system "$plist"
    echo "  $role: enabled, as $(account_of "$role")"
  fi
done

# Running slots take this install's slot script, runner and tool cache only
# when they start again. Restart them between jobs: take the job lock, which a
# running job holds until it ends, restart every running slot while holding
# it, and let go. A runner still waiting for a job is dropped and minted anew.
if [ -n "$running" ]; then
  say "restarting the running slots once no job runs"
  # shellcheck disable=SC2086 # $running is a list of launchd labels
  "$job_python" -I -c '
import fcntl, subprocess, sys
lock = open(sys.argv[1], "rb")
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print("  a job is running; waiting for it to end", flush=True)
    fcntl.flock(lock, fcntl.LOCK_EX)
for label in sys.argv[2:]:
    subprocess.run(["/bin/launchctl", "kickstart", "-k", label], check=True)
    print("  restarted " + label, flush=True)
' "$lib/job.lock" $running
fi
