#!/usr/bin/env bash
# Self-hosted GitHub Actions runner for Self-made's Projects CI.
#
#   runner.sh install     download (checksum-verified), register, LaunchAgent
#   runner.sh start       start it and route Projects CI here (PROJECTS_CI_RUNNER=local)
#   runner.sh stop        route Projects CI back to GitHub-hosted, then stop it
#   runner.sh status      service, GitHub's view of it, routing variable
#   runner.sh uninstall   stop, deregister, delete the runner folder
#
# Projects CI picks the runner with:
#   vars.PROJECTS_CI_RUNNER == 'local' (and not a Dependabot run) -> [self-hosted, self-made]
#   anything else                                                 -> ubuntu-latest
set -uo pipefail

here=$(cd "$(dirname -- "$0")" && pwd)
root=$(git -C "$here" rev-parse --show-toplevel)
dir=${LOCAL_CI_RUNNER_DIR:-$HOME/actions-runner/self-made}
version=${LOCAL_CI_RUNNER_VERSION:-2.338.2}
repo=${LOCAL_CI_REPO:-$(cd "$root" && gh repo view --json nameWithOwner -q .nameWithOwner 2>/dev/null)}
name=${LOCAL_CI_RUNNER_NAME:-$(scutil --get LocalHostName 2>/dev/null || hostname -s)-self-made}
var=PROJECTS_CI_RUNNER

die() { echo "runner: $*" >&2; exit 1; }
[ -n "$repo" ] || die "can't tell the GitHub repo (set LOCAL_CI_REPO=owner/name)"

installed() { [ -f "$dir/.runner" ]; }
svc() { (cd "$dir" && ./svc.sh "$@"); }
# Repository variable via the REST API (this gh predates `gh variable`).
get_route() {
    local v
    if v=$(gh api "repos/$repo/actions/variables/$var" -q .value 2>/dev/null); then echo "$v"; else echo unset; fi
}
set_route() {
    if [ "$(get_route)" = unset ]; then
        gh api -X POST "repos/$repo/actions/variables" -f name="$var" -f value="$1" >/dev/null
    else
        gh api -X PATCH "repos/$repo/actions/variables/$var" -f name="$var" -f value="$1" >/dev/null
    fi || die "could not set $var"
    echo "runner: $var=$1 (Projects CI -> $([ "$1" = local ] && echo this Mac || echo GitHub-hosted))"
}

install() {
    installed && { echo "runner: already installed in $dir"; return 0; }
    [ "$(uname -s)/$(uname -m)" = Darwin/arm64 ] || die "this installer is for macOS arm64"
    local tarball="actions-runner-osx-arm64-$version.tar.gz" tmp want got token
    tmp=$(mktemp -d)
    echo "runner: downloading $tarball from github.com/actions/runner"
    curl -fsSL -o "$tmp/$tarball" "https://github.com/actions/runner/releases/download/v$version/$tarball" \
        || die "download failed"
    want=$(gh api "repos/actions/runner/releases/tags/v$version" -q .body \
        | sed -n 's/.*<!-- BEGIN SHA osx-arm64 -->\([0-9a-f]\{64\}\)<!-- END SHA osx-arm64 -->.*/\1/p')
    got=$(shasum -a 256 "$tmp/$tarball" | awk '{print $1}')
    [ -n "$want" ] && [ "$want" = "$got" ] || die "checksum mismatch (want '$want', got '$got'); not installing"
    echo "runner: sha256 verified ($got)"
    mkdir -p "$dir"
    tar -xzf "$tmp/$tarball" -C "$dir" || die "extract failed"
    rm -rf "$tmp"

    token=$(gh api -X POST "repos/$repo/actions/runners/registration-token" -q .token) || die "no registration token"
    (cd "$dir" && ./config.sh --unattended --replace --url "https://github.com/$repo" --token "$token" \
        --name "$name" --labels self-made --work _work) || die "config.sh failed"

    # Jobs inherit .path: keep Anaconda's Python 3.9 and its tools out of it.
    tr ':' '\n' < "$dir/.path" | grep -vE '/(ana|mini)conda3/' | paste -sd: - > "$dir/.path.new" && mv "$dir/.path.new" "$dir/.path"
    grep -q '^LANG=' "$dir/.env" 2>/dev/null || echo 'LANG=en_US.UTF-8' >> "$dir/.env"

    svc install || die "svc.sh install failed"
    echo "runner: installed as $name (LaunchAgent). Run 'local-ci runner start' to route Projects CI here."
}

# Runner environment: job-start hook (disk guard) and tool cache. Read at service start.
set_hooks() {
    grep -vE '^(ACTIONS_RUNNER_HOOK_JOB_STARTED|RUNNER_TOOL_CACHE|AGENT_TOOLSDIRECTORY)=' "$dir/.env" > "$dir/.env.new" 2>/dev/null
    echo "ACTIONS_RUNNER_HOOK_JOB_STARTED=$here/job-started.sh" >> "$dir/.env.new"
    # setup-python on macOS otherwise installs into /Users/runner (GitHub-hosted
    # layout), which this user can't create. local-ci's toolchain shim reads here too.
    mkdir -p "$dir/_work/_tool"
    echo "RUNNER_TOOL_CACHE=$dir/_work/_tool" >> "$dir/.env.new"
    echo "AGENT_TOOLSDIRECTORY=$dir/_work/_tool" >> "$dir/.env.new"
    mv "$dir/.env.new" "$dir/.env"
}

start() {
    installed || die "not installed (local-ci runner install)"
    set_hooks
    svc stop >/dev/null 2>&1
    svc start
    set_route local
    # Wait (up to a minute) for GitHub to see the runner online.
    for _ in $(seq 12); do
        gh api "repos/$repo/actions/runners" -q '.runners[].status' 2>/dev/null | grep -qx online && break
        sleep 5
    done
}

stop() {
    set_route hosted
    installed && svc stop
    return 0
}

status() {
    local state route
    if installed; then
        state=$(svc status 2>/dev/null | grep -iE 'started|stopped|not' | head -1)
        echo "runner:      installed in ${dir/#$HOME/~} (${state:-unknown})"
    else
        echo "runner:      not installed"
    fi
    gh api "repos/$repo/actions/runners" -q '.runners[] | "github:      \(.name) \(.status)\(if .busy then " (busy)" else "" end) [\([.labels[].name] | join(","))]"' 2>/dev/null
    route=$(get_route)
    echo "routing:     $var=$route"
    if [ "$route" = local ] && ! gh api "repos/$repo/actions/runners" -q '.runners[].status' 2>/dev/null | grep -qx online; then
        echo "WARNING:     Projects CI is routed here but no runner is online: jobs will queue."
        echo "             Start it (local-ci runner start) or route back (local-ci runner stop)."
        return 1
    fi
}

uninstall() {
    local token
    set_route hosted
    installed || { echo "runner: not installed"; return 0; }
    svc stop; svc uninstall
    token=$(gh api -X POST "repos/$repo/actions/runners/remove-token" -q .token) || die "no remove token"
    (cd "$dir" && ./config.sh remove --token "$token") || die "config.sh remove failed"
    rm -rf "$dir"
    echo "runner: removed"
}

case "${1:-status}" in
    install|start|stop|status|uninstall) "$1" ;;
    *) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
