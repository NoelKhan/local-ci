#!/usr/bin/env bash
# Runner hook (ACTIONS_RUNNER_HOOK_JOB_STARTED): refuse a job when the disk is
# nearly full, instead of letting npm/pip installs fill it mid-job.
set -uo pipefail
min=${LOCAL_CI_RUNNER_MIN_FREE_GB:-5}
free=$(df -k "${RUNNER_WORKSPACE:-$HOME}" | awk 'NR==2 {print int($4 / 1048576)}')
echo "local-ci runner: ${free} GB free on this machine (minimum ${min} GB)"
if [ "$free" -lt "$min" ]; then
    echo "::error title=local-ci runner::only ${free} GB free; free some space or run 'local-ci runner stop' to use GitHub-hosted runners"
    exit 1
fi
