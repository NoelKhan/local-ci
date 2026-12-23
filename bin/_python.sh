# shellcheck shell=sh
# Pick a Python 3.9+ for the CI scripts: $PYTHON if set, else the newest of
# python3.13/3.12/python3/python on PATH, skipping Anaconda (its 3.9 makes
# virtualenvs that can't install current requirements).
ci_python() {
    if [ -n "${PYTHON:-}" ]; then echo "$PYTHON"; return 0; fi
    for c in python3.13 python3.12 python3 python; do
        p=$(command -v "$c" 2>/dev/null) || continue
        case "$p" in */anaconda3/*|*/miniconda3/*) continue ;; esac
        "$p" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null && { echo "$p"; return 0; }
    done
    echo "no Python 3.9+ found (set PYTHON=/path/to/python)" >&2
    return 1
}
