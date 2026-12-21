#!/bin/bash
# Run a job on a FreeBSD test host and fetch its results (README.md): the
# NUC side of the freebsd-arm64-test and freebsd-x86_64 jobs.
#
#   bash runner/freebsd-pi/run-job.sh --host HOST --job DIR --out DIR [--jobs N] [--budget SECONDS]
#
# HOST  an ssh destination from the job's ssh config (/etc/gf-testhost/config
#       in a NUC job: stx-pi4 for the Pi, stx-amd64-vm for the VM); root.
# DIR   a job run_list.py wrote (run.tsv and the files beside it).
# 1. copies DIR to /data/stxtest/<name> (a fresh folder: an earlier copy of
#    the same name is removed first), as one tar stream over ssh;
# 2. runs `stxtest check`, then `stxtest run ... --jobs N` (default 4, the
#    Pi 4's cores) within --budget (default 1500 s, under the 30-minute run);
# 3. copies <name>/results/ back into --out and removes the job's folder.
# Prints stxtest's summary line and the failed and timed-out tests with the
# tail of each log. Exit status: stxtest's (0 all passed or skipped, 1 a
# failure or timeout, 2 a refused run list), 3 the host not reached, 4 the
# budget spent.
set -euo pipefail

host=""
job=""
out=""
jobs=4
budget=1500
while [ $# -gt 0 ]; do
    case "$1" in
        --host) host=$2; shift 2 ;;
        --job) job=$2; shift 2 ;;
        --out) out=$2; shift 2 ;;
        --jobs) jobs=$2; shift 2 ;;
        --budget) budget=$2; shift 2 ;;
        -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
        *) echo "run-job: unknown argument $1" >&2; exit 2 ;;
    esac
done
[ -n "$host" ] && [ -n "$job" ] && [ -n "$out" ] || { sed -n '2,19p' "$0" >&2; exit 2; }
[ -f "$job/run.tsv" ] || { echo "run-job: $job has no run.tsv" >&2; exit 2; }
case $jobs in [1-8]) ;; *) echo "run-job: --jobs is 1 to 8" >&2; exit 2 ;; esac

ssh_options=(-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
if [ -f /etc/gf-testhost/config ]; then
    ssh_options+=(-F /etc/gf-testhost/config)
fi
name="job-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-0}-$(basename "$job" | tr -c 'A-Za-z0-9._\n-' '_')"
remote=/data/stxtest/$name
remote_ssh() { ssh "${ssh_options[@]}" "$host" "$@"; }

remote_ssh true || { echo "run-job: $host not reached" >&2; exit 3; }
remote_ssh "uname -mrs; df -h /data | tail -1"
echo "== copying $(du -sh "$job" | cut -f1) to $host:$remote"
tar -C "$job" -cf - . | remote_ssh "rm -rf '$remote' && mkdir -p '$remote' && LC_ALL=C tar -xf - -C '$remote'"
remote_ssh "/sbin/stxtest check '$remote'" || { echo "run-job: the run list is refused" >&2; exit 2; }
echo "== running (--jobs $jobs, budget ${budget}s)"
rc=0
timeout --kill-after=30 "$budget" ssh "${ssh_options[@]}" "$host" "/sbin/stxtest run '$remote' --jobs $jobs" || rc=$?
if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
    # The runner and its tests on the host outlive the ssh that timed out.
    remote_ssh "/bin/pkill -KILL -f '$remote'" || true
fi
mkdir -p "$out"
remote_ssh "LC_ALL=C tar -C '$remote' -cf - results" | tar -xf - -C "$out" || echo "run-job: no results fetched" >&2
remote_ssh "rm -rf '$remote'" || true
if [ -f "$out/results/results.tsv" ]; then
    awk -F'\t' '$2 == "failed" || $2 == "timeout" || $2 == "not-started" {print $1}' "$out/results/results.tsv" |
        while read -r failed; do
            echo "== $failed ($(awk -F'\t' -v n="$failed" '$1 == n {print $2, "exit", $3, $4 " ms"}' "$out/results/results.tsv"))"
            tail -n 40 "$out/results/$failed.log" 2>/dev/null || true
        done
fi
[ "$rc" -ne 124 ] && [ "$rc" -ne 137 ] || { echo "run-job: budget of ${budget}s spent" >&2; exit 4; }
exit "$rc"
