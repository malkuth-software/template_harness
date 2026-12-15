#!/bin/bash
# ACTIONS_RUNNER_HOOK_JOB_STARTED: register the job in the live-job registry.
/usr/local/bin/gf-report start >/dev/null 2>&1 || true
exit 0
