# shellcheck shell=bash
# Throwaway sparse worktrees: a check sees exactly one commit's files (root
# files, scripts/ and one project), never the user's working tree.

# lci_snapshot_create <repo-root> <commit> <project> <dir>
lci_snapshot_create() {
    local root=$1 commit=$2 project=$3 dir=$4
    git -C "$root" worktree add --quiet --detach --no-checkout "$dir" "$commit" || return 1
    # Per-worktree sparse config, so the main checkout stays a full checkout.
    git -C "$root" config extensions.worktreeConfig true
    git -C "$dir" config --worktree core.sparseCheckout true
    printf '%s\n' '/*' '!/*/' '/scripts/' "/$project/" > "$(git -C "$dir" rev-parse --git-path info/sparse-checkout)"
    git -C "$dir" -c advice.detachedHead=false checkout --quiet --detach "$commit" || return 1
}

# lci_snapshot_remove <repo-root> <dir>
lci_snapshot_remove() {
    local root=$1 dir=$2
    [ -d "$dir" ] || return 0
    git -C "$root" worktree remove --force "$dir" 2>/dev/null || rm -rf "$dir"
    git -C "$root" worktree prune
}
