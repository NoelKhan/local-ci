# shellcheck shell=bash
# Run check-project.sh for many projects in parallel, each in its own snapshot,
# and write runs/<id>/report.md. Needs LCI_ROOT, LCI_HOME and LCI_SELF set.

LCI_WORK=${LOCAL_CI_WORK:-$HOME/.cache/local-ci/work}
LCI_JOBS=${LOCAL_CI_JOBS:-3}
LCI_MIN_FREE_GB=${LOCAL_CI_MIN_FREE_GB:-8}

lci_free_gb() {
    mkdir -p "$LCI_WORK"
    df -k "$LCI_WORK" | awk 'NR==2 {print int($4 / 1048576)}'
}

# Worker (runs under xargs): lci_check_one <run-dir> <commit> <project>
# Writes <project>.log, <project>.summary and <project>.status
# ("pass|fail|skip <seconds> <note>").
lci_check_one() {
    local run_dir=$1 commit=$2 project=$3 base work src rc=0 start secs free note
    base="$run_dir/$project"
    work="$LCI_WORK/$(basename "$run_dir")/$project"
    src="$work/src"
    start=$(date +%s)

    if ! git -C "$LCI_ROOT" cat-file -e "$commit:$project" 2>/dev/null; then
        echo "skip 0 not in $(git -C "$LCI_ROOT" rev-parse --short "$commit") (uncommitted?)" > "$base.status"
        echo "[local-ci] skip $project (not in that commit)"
        return 0
    fi
    free=$(lci_free_gb)
    if [ "$free" -lt "$LCI_MIN_FREE_GB" ]; then
        echo "skip 0 disk: ${free} GB free < ${LCI_MIN_FREE_GB} GB" > "$base.status"
        echo "[local-ci] skip $project (only ${free} GB free)"
        return 0
    fi

    mkdir -p "$work/tmp"
    trap 'lci_snapshot_remove "$LCI_ROOT" "$src"; rm -rf "$work"; exit 130' INT TERM
    echo "[local-ci] start $project"
    if ! lci_snapshot_create "$LCI_ROOT" "$commit" "$project" "$src" > "$base.log" 2>&1; then
        echo "fail 0 snapshot failed" > "$base.status"
        lci_snapshot_remove "$LCI_ROOT" "$src"
        rm -rf "$work"
        return 0
    fi

    (
        export TMPDIR="$work/tmp" GITHUB_STEP_SUMMARY="$base.summary"
        unset RUNNER_TEMP
        cd "$src" && timeout_cmd scripts/ci/check-project.sh "$project"
    ) >> "$base.log" 2>&1 || rc=$?

    secs=$(( $(date +%s) - start ))
    if [ "$rc" -eq 0 ]; then
        echo "pass $secs" > "$base.status"
    else
        note=$(grep -o '::error title=[^:]*::.*' "$base.log" | sed 's/^::error title=[^:]*:://; s/ failed (exit [0-9]*)$//' | paste -sd ';' -)
        [ "$rc" -eq 124 ] && note="timeout after ${LOCAL_CI_TIMEOUT:-1800}s${note:+; $note}"
        echo "fail $secs ${note:-exit $rc}" > "$base.status"
    fi
    echo "[local-ci] $( cut -d' ' -f1 < "$base.status") $project (${secs}s)"
    lci_snapshot_remove "$LCI_ROOT" "$src"
    rm -rf "$work"
    trap - INT TERM
}

# Projects CI gives each job 30 minutes; do the same (perl: no coreutils timeout on macOS).
timeout_cmd() {
    perl -e 'my $t = shift; my $pid = fork; if (!$pid) { setpgrp(0, 0); exec @ARGV or exit 127 }
             local $SIG{ALRM} = sub { kill "-TERM", $pid; sleep 5; kill "-KILL", $pid; exit 124 };
             local $SIG{INT} = local $SIG{TERM} = sub { kill "-TERM", $pid; exit 130 };
             alarm $t; waitpid $pid, 0; exit($? & 127 ? 128 + ($? & 127) : $? >> 8)' \
        "${LOCAL_CI_TIMEOUT:-1800}" "$@"
}

# lci_run_projects <label> <commit> <project>... ; returns 0 iff none failed
lci_run_projects() {
    local label=$1 commit=$2 id run_dir p status secs note pass=0 fail=0 skip=0 sha
    shift 2
    id="$(date +%Y%m%d-%H%M%S)-$label"
    run_dir="$LCI_HOME/runs/$id"
    mkdir -p "$run_dir"
    ln -sfn "$id" "$LCI_HOME/runs/latest"
    sha=$(git -C "$LCI_ROOT" rev-parse --short "$commit")
    printf '%s\n' "$@" > "$run_dir/projects.txt"
    echo "[local-ci] $label: $# project(s) at $sha, $LCI_JOBS at a time; logs in ${run_dir#"$LCI_ROOT"/}"
    echo "[local-ci] toolchain: $LOCAL_CI_TOOLCHAIN"

    trap 'echo "[local-ci] interrupted"; rm -rf "${LCI_WORK:?}/$id"; git -C "$LCI_ROOT" worktree prune; exit 130' INT TERM
    printf '%s\n' "$@" | xargs -P "$LCI_JOBS" -I{} "$LCI_SELF" _check-one "$run_dir" "$commit" {}
    trap - INT TERM
    rm -rf "${LCI_WORK:?}/$id"
    git -C "$LCI_ROOT" worktree prune

    {
        echo "# local-ci $label at $sha"
        echo
        echo "Run $id. Toolchain: $LOCAL_CI_TOOLCHAIN."
        echo
        echo "| Project | Result | Time | Failed steps / note |"
        echo "| --- | --- | --- | --- |"
        while IFS= read -r p; do
            if [ -f "$run_dir/$p.status" ]; then
                read -r status secs note < "$run_dir/$p.status"
            else
                status=fail secs=0 note="no result (worker crashed?)"
            fi
            case "$status" in pass) pass=$((pass + 1)) ;; skip) skip=$((skip + 1)) ;; *) fail=$((fail + 1)) ;; esac
            echo "| $p | $status | ${secs}s | ${note:-} |"
        done < "$run_dir/projects.txt"
        echo
        echo "**$pass passed, $fail failed, $skip skipped.** Logs: \`<project>.log\` in this folder."
    } > "$run_dir/report.md"

    echo "[local-ci] $label: $pass passed, $fail failed, $skip skipped. Report: ${run_dir#"$LCI_ROOT"/}/report.md"
    if [ "$fail" -gt 0 ]; then
        grep -E '\| fail \|' "$run_dir/report.md" | sed 's/^/[local-ci]   /'
        return 1
    fi
    return 0
}
