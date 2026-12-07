#!/bin/sh
# The bootstrap entry a person uses on this host, for the bootstrap proof:
# bootstrap.ps1 through Windows PowerShell on Windows, bootstrap.sh elsewhere.
#
#   sh .github/scripts/bootstrap_entry.sh [BOOTSTRAP ARGUMENT...]
set -eu

harness=$(cd "$(dirname "$0")/../.." && pwd)
if [ "${RUNNER_OS:-}" = Windows ]; then
    # Git Bash's pwd -W spells the directory as Windows does (D:/a/x), which PowerShell reads.
    exec powershell.exe -NoProfile -NonInteractive -File "$(cd "$harness" && pwd -W)/bootstrap.ps1" "$@"
fi
exec sh "$harness/bootstrap.sh" "$@"
