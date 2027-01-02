#!/bin/bash
# The appliance's job-started hook (ACTIONS_RUNNER_HOOK_JOB_STARTED, set by
# gf-mac-runner-slot): one job at a time on the Mac, across both roles.
#
# It waits for an exclusive lock on the root-owned, read-only file
# /usr/local/lib/gf-runner/job.lock (flock needs only a read descriptor, so
# the job accounts share no writable file), then leaves a holder process
# that keeps it for the rest of the job. The lock goes when the holder dies:
# the runner kills the job's processes when the job ends, and the slot then
# kills every process of the account.
#
# A job waits here while another role's job runs, and the wait counts
# against its timeout-minutes.
set -eu
lock=${GF_JOB_LOCK:-/usr/local/lib/gf-runner/job.lock}
held="${RUNNER_TEMP:?the runner sets RUNNER_TEMP}/.gf-job-lock-held"
err="${RUNNER_TEMP}/.gf-job-lock.err"
rm -f "$held" "$err"
# The tool cache's Python (first on the job's PATH, put there by the slot), not
# /usr/bin/python3, which is a stub that starts the developer tools' Python.
python=$(command -v python3) || { echo "::error::gf-mac-job-lock.sh: no python3 on PATH"; exit 1; }
echo "gf-mac-job-lock.sh: waiting for the job lock (one job at a time on this Mac)"
# No nohup: on macOS it refuses to run without a terminal. The holder ignores
# SIGHUP itself and reads nothing.
"$python" -I -c '
import fcntl, signal, sys
signal.signal(signal.SIGHUP, signal.SIG_IGN)
lock = open(sys.argv[1], "rb")
fcntl.flock(lock, fcntl.LOCK_EX)
open(sys.argv[2], "w").close()
while True:
    signal.pause()
' "$lock" "$held" </dev/null >/dev/null 2>"$err" &
holder=$!
while [ ! -e "$held" ]; do
  kill -0 "$holder" 2>/dev/null || { echo "::error::gf-mac-job-lock.sh: the lock holder exited before taking $lock"; cat "$err" 2>/dev/null; exit 1; }
  sleep 2
done
echo "gf-mac-job-lock.sh: held"
echo "gf-mac-job-lock.sh: tool cache ${RUNNER_TOOL_CACHE:-unset}, python3 $(command -v python3)"
