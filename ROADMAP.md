# Roadmap

## v1 (done)

A pre-push gate, sweeps, reports, project detection with an optional `local-ci.json`, a hook installer, and a self-hosted
runner for private repositories.

## Next

- pnpm, yarn, Bun and uv, chosen by lockfile.
- An option to refuse the push when a check was skipped for lack of disk.
- Work out which projects depend on each other from npm and Cargo workspaces, instead of listing `shared` by hand.
- Reuse dependency installs between runs when the lockfile hasn't changed.
- A package, so `pipx install` works.

## Not planned

- Running GitHub workflow files locally. [act](https://github.com/nektos/act) does that.
- A sandbox for untrusted code.
