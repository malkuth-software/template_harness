#!/bin/bash
# ACTIONS_RUNNER_HOOK_JOB_COMPLETED: a job that does not hold has ended.
/usr/local/bin/gf-report end >/dev/null 2>&1 || true
exit 0
