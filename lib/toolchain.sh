# shellcheck shell=bash
# Toolchain for local checks: match Projects CI (Python 3.12, Node 22, JDK 21)
# as closely as this Mac allows, and never use Anaconda's Python 3.9.
#
# Sourced by bin/local-ci. lci_toolchain_env exports PATH, JAVA_HOME and
# LOCAL_CI_TOOLCHAIN (a one-line description for reports).

LCI_RUNNER_DIR=${LOCAL_CI_RUNNER_DIR:-$HOME/actions-runner/self-made}
LCI_TOOL_CACHE=${LOCAL_CI_TOOL_CACHE:-$LCI_RUNNER_DIR/_work/_tool}

# Newest folder matching a glob, or nothing.
lci_newest() {
    local hit="" d
    for d in "$@"; do [ -e "$d" ] && hit=$d; done
    [ -n "$hit" ] && echo "$hit"
    return 0
}

# Pick the Python CI uses (3.12) from the runner's tool cache (setup-python
# fills it once the self-hosted runner has run a job), else Homebrew 3.13.
lci_pick_python() {
    local p
    p=$(lci_newest "$LCI_TOOL_CACHE"/Python/3.12.*/arm64/bin/python3.12)
    [ -n "$p" ] || p=$(lci_newest "$LCI_TOOL_CACHE"/Python/3.12.*/x64/bin/python3.12)
    for c in "$p" /usr/local/bin/python3.12 /opt/homebrew/bin/python3.12 \
        /usr/local/bin/python3.13 /opt/homebrew/bin/python3.13; do
        [ -n "$c" ] && [ -x "$c" ] && { echo "$c"; return 0; }
    done
    return 1
}

lci_pick_node_bin() {
    local d
    d=$(lci_newest "$LCI_TOOL_CACHE"/node/22.*/arm64/bin)
    [ -n "$d" ] && [ -x "$d/node" ] && echo "$d"
    return 0
}

lci_pick_java_home() {
    local c
    for c in "$LCI_TOOL_CACHE"/Java_Temurin-Hotspot_jdk/21.*/arm64/Contents/Home \
        /usr/local/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home \
        /opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home; do
        [ -x "$c/bin/java" ] && { echo "$c"; return 0; }
    done
    return 0
}

# lci_toolchain_env <shim-dir>
lci_toolchain_env() {
    local shims=$1 py node_bin java_home go_bin clean_path="" entry old_ifs
    mkdir -p "$shims"

    py=$(lci_pick_python) || { echo "local-ci: no Python 3.12/3.13 found" >&2; return 1; }
    ln -sf "$py" "$shims/python"
    ln -sf "$py" "$shims/python3"

    # Drop Anaconda from PATH: its python/pip/black are 3.9-era and break checks.
    old_ifs=$IFS
    IFS=:
    for entry in $PATH; do
        case "$entry" in */anaconda3/*|*/miniconda3/*) continue ;; esac
        clean_path="${clean_path:+$clean_path:}$entry"
    done
    IFS=$old_ifs

    node_bin=$(lci_pick_node_bin)
    go_bin=$(lci_newest "$LCI_TOOL_CACHE"/go/*/arm64/bin)
    PATH="$shims${node_bin:+:$node_bin}${go_bin:+:$go_bin}:$clean_path"
    export PATH

    java_home=$(lci_pick_java_home)
    if [ -n "$java_home" ]; then
        JAVA_HOME=$java_home
        PATH="$JAVA_HOME/bin:$PATH"
        export JAVA_HOME PATH
    fi

    LOCAL_CI_TOOLCHAIN="python $("$py" -c 'import platform,sys;print(sys.version.split()[0],platform.machine())')"
    LOCAL_CI_TOOLCHAIN="$LOCAL_CI_TOOLCHAIN; node $(node -p 'process.version+" "+process.arch' 2>/dev/null || echo none)"
    LOCAL_CI_TOOLCHAIN="$LOCAL_CI_TOOLCHAIN; java $(java -version 2>&1 | awk -F'"' 'NR==1{print $2}')"
    LOCAL_CI_TOOLCHAIN="$LOCAL_CI_TOOLCHAIN; go $(go env GOVERSION 2>/dev/null || echo none)"
    LOCAL_CI_TOOLCHAIN="$LOCAL_CI_TOOLCHAIN; dotnet $(dotnet --version 2>/dev/null || echo none)"
    export LOCAL_CI_TOOLCHAIN
}
