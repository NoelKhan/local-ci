#!/usr/bin/env bash
# local-ci's own checks. Usage: bash ci/run.sh [--fast]   (STAGES=a,b picks stages)
# No network and nothing to install; --fast and the full run are the same.
# shellcheck source=ci/lib.sh disable=SC1091
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
ci_init "$@"
# shellcheck source=bin/_python.sh disable=SC1091
. bin/_python.sh
PY=$(ci_python) || exit 2
export PYTHONDONTWRITEBYTECODE=1

lint_shell() {
  if ! command -v shellcheck >/dev/null; then echo "shellcheck not installed; syntax only"; bash -n ci/*.sh templates/*.sh runner/*.sh && sh -n bin/local-ci; return; fi
  shellcheck -x bin/local-ci bin/_python.sh ci/run.sh templates/*.sh runner/*.sh
}

ci_stage shell lint_shell
ci_stage units "$PY" -m unittest tests.test_projects tests.test_check_env tests.test_lib_drift tests.test_shared_copies
ci_stage standalone "$PY" -m unittest tests.test_standalone
case "$(uname -s)" in
  MINGW* | MSYS*) echo "template: not run on Windows, where Git Bash can't make its 'latest' symlink" ;;
  *) ci_stage template bash templates/test-ci-lib.sh ;;
esac
ci_finish
