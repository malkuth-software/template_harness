#!/bin/sh
# Install the Ubuntu 24.04 packages of one CI profile, reusing downloaded
# packages kept in an Actions cache.
#
#   sh harness/install_linux_ci_packages.sh <profile> <archive-directory>
#
# profile: a [linux_packages.<profile>] table of the project file (GUI.Forms:
# toolkit for the native and sanitizer jobs, programs for release.yml);
# harness/project.py prints its packages, so python3 (3.11 or later, for
# tomllib; Ubuntu 24.04 has 3.12) and HARNESS_PROJECT or harness.toml must
# be in place.
# archive-directory: where apt keeps the downloaded .deb files. The workflow
# restores it from an Actions cache before this runs and, on main, saves it
# afterwards; the cache key must hash this file and the project file, so a
# changed package set starts a new cache.
#
# Why: the runners' Ubuntu mirror (azure.archive.ubuntu.com) sometimes serves
# at 40-260 kB/s, and the 30 MB of Ubuntu packages then took 7-11 minutes
# (run 39806663239). The LLVM archive (about 1.2 GB) is not kept: it comes
# from GitHub's release storage, which stays fast. apt still reads
# the current package lists: a package whose version moved on is downloaded
# again, and everything installed is exactly what apt would install without
# the cache.
set -eu

profile=$1
archives=$2

# The package set lives in the project file; an unknown profile exits 2.
packages=$(python3 "$(dirname "$0")/project.py" linux-packages "$profile")

# The compiler is LLVM's own release archive of the pinned release
# (harness/linux_llvm.py, [linux_llvm.*] in harness/toolchain.lock;
# coordinator ruling, 2026-12-06), not a package: apt.llvm.org serves only
# snapshots of a release branch, and Ubuntu 24.04's Clang 18 rejects the
# existing in-class friend exception specifications. It is unpacked under
# the workspace's .toolchain/ and named as apt.llvm.org's packages are
# (/usr/lib/llvm-23, clang-23, lld-23, clang-tidy-23, ...), so the project
# files' package tables name no LLVM package.
sudo apt-get update
mkdir -p "$archives/partial"
kept_before=$(find "$archives" -maxdepth 1 -name '*.deb' | wc -l)
started=$(date +%s)
# shellcheck disable=SC2086 # the package list is split into words on purpose
sudo apt-get install -y -o Dir::Cache::Archives="$archives" $packages
finished=$(date +%s)
echo "installed the $profile packages in $((finished - started)) s; $kept_before kept packages were available"

# The kept packages are made readable by the runner user, which saves the
# cache.
sudo rm -f "$archives/lock"
sudo chown -R "$(id -u):$(id -g)" "$archives"
echo "$(find "$archives" -maxdepth 1 -name '*.deb' | wc -l) packages kept for the next run"

prefix=$(python3 "$(dirname "$0")/linux_llvm.py" install)
echo "LLVM $(basename "$prefix") is /usr/lib/llvm-23"
echo /usr/lib/llvm-23/bin >> "$GITHUB_PATH"
