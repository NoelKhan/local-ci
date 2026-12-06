#!/usr/bin/env bash
# ci/lib.sh: stage runner, timing, disk check and report writer for an app's
# ci/run.sh. Source it from ci/run.sh:
#
#   . "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
#   ci_init "$@"
#   ci_stage lint npm run lint
#   ci_full_stage e2e npm run e2e
#   ci_docker_stage services bash scripts/smoke.sh
#   ci_finish
#
# Source of truth: local-ci/templates/ci-lib.sh in Self-made. Apps hold a
# byte-identical copy (`local-ci doctor` reports copies that differ).
# Works on macOS bash 3.2 (no associative arrays, no mapfile).
#
# Environment: STAGES=a,b picks stages (empty = all); CI_MIN_FREE_GB (default
# 5) is the free-disk floor below which stages are skipped; CI_DOCKER_TIMEOUT
# (default 20) is how long `docker info` may take before docker stages skip.
# Output: <app>/.ci/<YYYYmmdd-HHMMSS>/{report.json,report.md,<stage>.log} and
# a <app>/.ci/latest symlink. Stages get TMPDIR/TMP/TEMP in the run's tmp/
# folder, so temp files stay inside the repo; it is removed when the run
# passes and kept when it fails. A run where no stage passed or failed (all
# skipped, or STAGES matched none) fails: it checked nothing.

CI_MODE=full
CI_ROOT=
CI_RUN=
CI_REL=
CI_START=0
CI_STARTED_AT=
CI_LOWDISK=0
CI_COUNT=0
CI_N=()
CI_S=()
CI_T=()
CI_L=()
CI_R=()

_ci_esc() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr '\n\t' '  ' | tr -d '\000-\010\013\014\016-\037'; }

# A report.md table cell: | escaped, newlines flattened.
_ci_md() { printf '%s' "$1" | tr '\n\t' '  ' | sed -e 's/|/\\|/g'; }

_ci_free_kb() { df -k . | awk 'NR>1 {v=$4} END {print v+0}'; }

_ci_selected() {
  [ -z "${STAGES:-}" ] && return 0
  case ",${STAGES}," in
    *",$1,"*) return 0 ;;
  esac
  return 1
}

_ci_record() { # name status seconds log reason
  CI_N[CI_COUNT]="$1"
  CI_S[CI_COUNT]="$2"
  CI_T[CI_COUNT]="$3"
  CI_L[CI_COUNT]="$4"
  CI_R[CI_COUNT]="$5"
  CI_COUNT=$((CI_COUNT + 1))
}

ci_init() {
  CI_MODE=full
  local arg
  for arg in "$@"; do
    [ "$arg" = "--fast" ] && CI_MODE=fast
  done
  CI_ROOT="$(cd "$(dirname "${BASH_SOURCE[1]}")/.." && pwd)" || return 1
  cd "$CI_ROOT" || return 1
  local ts n=0 dir
  ts="$(date +%Y%m%d-%H%M%S)"
  mkdir -p .ci
  dir="$ts"
  while ! mkdir ".ci/$dir" 2>/dev/null; do
    n=$((n + 1))
    dir="$ts-$n"
  done
  CI_REL=".ci/$dir"
  CI_RUN="$CI_ROOT/$CI_REL"
  CI_START="$(date +%s)"
  CI_STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  CI_LOWDISK=0
  CI_COUNT=0
  CI_N=()
  CI_S=()
  CI_T=()
  CI_L=()
  CI_R=()
  mkdir -p "$CI_RUN/tmp" || return 1
  TMPDIR="$CI_RUN/tmp"
  TMP="$TMPDIR"
  TEMP="$TMPDIR"
  export TMPDIR TMP TEMP
  echo "ci: mode=$CI_MODE root=$CI_ROOT report=$CI_REL"
}

ci_skip() { # name reason
  _ci_record "$1" skip 0 "" "$2"
  echo "[$1] skip: $2"
}

ci_stage() { # name cmd...
  local name="$1"
  shift
  _ci_selected "$name" || return 0
  local min_kb=$(( ${CI_MIN_FREE_GB:-5} * 1024 * 1024 ))
  if [ "$CI_LOWDISK" = 1 ] || [ "$(_ci_free_kb)" -lt "$min_kb" ]; then
    CI_LOWDISK=1
    ci_skip "$name" "low disk"
    return 0
  fi
  local log="$CI_REL/$name.log" rcf="$CI_RUN/.$name.rc" t0 t1 rc status
  echo "[$name] start"
  t0="$(date +%s)"
  # No `||` on this pipeline: it would switch off errexit inside the stage. The
  # EXIT trap records the stage's status even when a caller's `set -e` aborts
  # it, and exits 0 so `set -eo pipefail` in the caller never kills the run.
  # Lines starting with `::` (GitHub workflow commands such as ::group::) keep
  # no prefix, or GitHub would not see them.
  (
    trap 'echo $? >"$rcf"; exit 0' EXIT
    ( "$@" )
  ) </dev/null 2>&1 | { tee "$CI_ROOT/$log" || cat >/dev/null; } |
    { sed -e "/^::/!s/^/[$name] /" || cat >/dev/null; }
  t1="$(date +%s)"
  rc=1
  [ -f "$rcf" ] && rc="$(cat "$rcf")"
  rm -f "$rcf"
  status=fail
  [ "$rc" = 0 ] && status=pass
  _ci_record "$name" "$status" "$((t1 - t0))" "$log" ""
  echo "[$name] $status ($((t1 - t0))s)"
  return 0
}

ci_full_stage() { # name cmd...
  [ "$CI_MODE" = full ] || return 0
  ci_stage "$@"
}

# docker info, given CI_DOCKER_TIMEOUT seconds (default 20): 0 = up, 1 = not
# running, 2 = no answer (a stuck daemon or Docker Desktop still starting).
_ci_docker_up() {
  local ticks=$(( ${CI_DOCKER_TIMEOUT:-20} * 5 )) pid
  docker info >/dev/null 2>&1 &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    if [ "$ticks" -le 0 ]; then
      kill "$pid" 2>/dev/null
      wait "$pid" 2>/dev/null
      return 2
    fi
    sleep 0.2
    ticks=$((ticks - 1))
  done
  wait "$pid" 2>/dev/null && return 0
  return 1
}

ci_docker_stage() { # name cmd...
  [ "$CI_MODE" = full ] || return 0
  _ci_selected "$1" || return 0
  local up=0
  _ci_docker_up || up=$?
  case "$up" in
    0) ci_stage "$@" ;;
    2) ci_skip "$1" "docker not responding after ${CI_DOCKER_TIMEOUT:-20}s" ;;
    *) ci_skip "$1" "docker not running" ;;
  esac
}

ci_finish() {
  local total i failed=0 checked=0 json="$CI_RUN/report.json" md="$CI_RUN/report.md"
  total=$(($(date +%s) - CI_START))
  {
    printf '{"started_at":"%s","mode":"%s","stages":[' "$CI_STARTED_AT" "$CI_MODE"
    i=0
    while [ "$i" -lt "$CI_COUNT" ]; do
      [ "$i" -gt 0 ] && printf ','
      printf '{"name":"%s","status":"%s","seconds":%s,"log":"%s"' \
        "$(_ci_esc "${CI_N[$i]}")" "${CI_S[$i]}" "${CI_T[$i]}" "$(_ci_esc "${CI_L[$i]}")"
      [ -n "${CI_R[$i]}" ] && printf ',"reason":"%s"' "$(_ci_esc "${CI_R[$i]}")"
      printf '}'
      i=$((i + 1))
    done
    printf '],"total_seconds":%s}\n' "$total"
  } >"$json"
  {
    printf '# CI report (%s)\n\nStarted %s, %ss total.\n\n' "$CI_MODE" "$CI_STARTED_AT" "$total"
    printf '| stage | status | seconds | log / reason |\n| --- | --- | --- | --- |\n'
    i=0
    while [ "$i" -lt "$CI_COUNT" ]; do
      printf '| %s | %s | %s | %s |\n' "$(_ci_md "${CI_N[$i]}")" "${CI_S[$i]}" "${CI_T[$i]}" \
        "$(_ci_md "${CI_R[$i]:-${CI_L[$i]}}")"
      i=$((i + 1))
    done
  } >"$md"
  ln -sfn "${CI_REL#.ci/}" "$CI_ROOT/.ci/latest"
  echo
  cat "$md"
  i=0
  while [ "$i" -lt "$CI_COUNT" ]; do
    [ "${CI_S[$i]}" = fail ] && failed=1
    [ "${CI_S[$i]}" = skip ] && [ "${CI_R[$i]}" = "low disk" ] && failed=1
    [ "${CI_S[$i]}" = skip ] || checked=1
    i=$((i + 1))
  done
  if [ "$checked" = 0 ]; then
    echo "ci: nothing was checked (every selected stage was skipped or none matched STAGES)"
    failed=1
  fi
  [ "$failed" = 0 ] && rm -rf "$CI_RUN/tmp"
  return "$failed"
}
