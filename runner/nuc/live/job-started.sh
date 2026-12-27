#!/bin/bash
# ACTIONS_RUNNER_HOOK_JOB_STARTED: refuse a fork's pull request, then register
# the job in the live-job registry.
#
# The workflows route a fork's pull request to GitHub's runners (the runs-on
# expression), and the org asks approval for outside contributors. This is the
# host's own check behind both: a pull_request or pull_request_target event
# whose head repository is not the workflow's repository ends here, before any
# step runs, and the runner fails the job (a hook that exits non-zero does).
event=${GITHUB_EVENT_NAME:-}
case "$event" in
  pull_request|pull_request_target|pull_request_review|pull_request_review_comment)
    head=$(jq -r '.pull_request.head.repo.full_name // empty' "${GITHUB_EVENT_PATH:-/dev/null}" 2>/dev/null || true)
    if [ -z "$head" ] || [ "$head" != "${GITHUB_REPOSITORY:-}" ]; then
      echo "::error::this self-hosted runner takes no pull request from another repository (head: ${head:-unknown})"
      exit 1
    fi
    ;;
esac
/usr/local/bin/gf-report start >/dev/null 2>&1 || true
exit 0
