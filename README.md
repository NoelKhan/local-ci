# local-ci

Run Self-made's CI on this Mac instead of paying for GitHub Actions minutes.
Self-made is private, so every Actions minute it uses is billed against a
3,000-minute monthly allowance. This Mac is free.

There are three parts:

| Part                           | What it does                                                                                               |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------- |
| **Gate** (`.husky/pre-push`)   | Before `git push`, checks every project the push changes and refuses the push if one fails.                |
| **Sweep** (`local-ci sweep`)   | Checks any set of projects, or all of them, in the background and writes a report.                         |
| **Runner** (`local-ci runner`) | A self-hosted GitHub Actions runner on this Mac. Projects CI runs on it, costing 0 minutes, while it's on. |

All three run [`scripts/ci/check-project.sh`](../scripts/ci/check-project.sh),
the same script Projects CI runs, so a local result and a GitHub result mean
the same thing.

## Commands

```bash
local-ci/bin/local-ci gate                 # projects changed since origin/master
local-ci/bin/local-ci sweep --all          # every project (about 170; takes hours)
local-ci/bin/local-ci sweep mockpos tech-forum
local-ci/bin/local-ci report               # latest report
local-ci/bin/local-ci doctor               # toolchain vs CI, disk, runner
local-ci/bin/local-ci runner status        # install | start | stop | status | uninstall
```

`make gate`, `make sweep P="a b"`, `make sweep-all` and `make doctor` do the
same from the repo root.

## How a check runs

1. **Snapshot.** A throwaway sparse `git worktree` of the commit holds the root
   files, `scripts/` and the one project, under `~/.cache/local-ci/work`. Your
   working tree isn't used. Uncommitted edits, including another session's,
   can't change the result, and lint scripts that use `--fix` can't rewrite
   your files. A project that isn't in the commit yet is reported as skipped.
2. **Toolchain.** A shim directory goes first on PATH. `python` is Python 3.12
   from the runner's tool cache if it's there, else Homebrew 3.13, and never
   Anaconda's 3.9. Node 22 and Go come from the tool cache when present, and
   `JAVA_HOME` is JDK 21. `doctor` shows any remaining differences from CI.
3. **Run.** `check-project.sh <project>` runs with its own `TMPDIR`, a
   30-minute limit (like CI's job timeout), and a log in
   `local-ci/runs/<run>/<project>.log`.
4. **Clean up.** The snapshot is deleted, along with its node_modules, venvs
   and builds. A project doesn't start if the disk has less than 8 GB free;
   it's marked `skip`.

Settings (environment variables):

| Variable               | Default                  | Controls                                  |
| ---------------------- | ------------------------ | ----------------------------------------- |
| `LOCAL_CI_JOBS`        | 3                        | projects checked at once                  |
| `LOCAL_CI_MIN_FREE_GB` | 8                        | minimum free disk before a project starts |
| `LOCAL_CI_TIMEOUT`     | 1800                     | seconds per project                       |
| `LOCAL_CI_WORK`        | `~/.cache/local-ci/work` | where snapshots go                        |

## The pre-push gate

`git push` runs `local-ci gate <remote tip> <local tip>` for each ref. A new
branch is compared with its merge-base with `origin/master`, and branch
deletions are skipped. Projects are chosen by `changed-projects.sh`, so the
rules match Projects CI: docs-only changes, `_archive/` and projects with
their own workflow (`.github/ci/projects-ci-skip.txt`) aren't checked. If
nothing needs checking, the push goes straight through.

## Projects with their own `ci/run.sh`

A project with an executable `ci/run.sh` at its root opts out of stack
auto-detection: `check-project.sh` runs that script and nothing else, so the
gate, sweeps and Projects CI all use the project's own checks. It runs
`ci/run.sh --fast` by default, which must stay quick and must never start
Docker or other services. Set `PROJECT_CI_MODE=full` to run `ci/run.sh` with no
flag for the project's complete run (this is not for the gate: full runs are
started by hand, for example `make ci` in `streamlab/`).

```bash
DRY_RUN=1 scripts/ci/check-project.sh streamlab   # shows: ci/run.sh --fast
PROJECT_CI_MODE=full scripts/ci/check-project.sh streamlab
```

`streamlab` is the first project to use this.

## The self-hosted runner

```bash
local-ci/bin/local-ci runner install   # once: download (sha256-checked), register, LaunchAgent
local-ci/bin/local-ci runner start     # route Projects CI here
local-ci/bin/local-ci runner stop      # route it back to GitHub-hosted
```

`projects-ci.yml` picks where to run from the repository variable
`PROJECTS_CI_RUNNER`:

- `local` sends jobs to `[self-hosted, self-made]`, this Mac.
- Anything else, or no variable, sends them to `ubuntu-latest`.
- Dependabot runs always go to `ubuntu-latest`, so third-party dependency bumps
  never execute on this Mac.

`start` and `stop` flip the variable. **If the Mac is asleep or off while the
variable says `local`, jobs wait for it** (GitHub cancels them after 24 hours).
Run `runner stop` before a long shutdown. `doctor` and `runner status` warn
when the variable says `local` but no runner is online.

The runner lives in `~/actions-runner/self-made`, outside the repo. Its PATH
leaves out Anaconda. Setup actions download their toolchains (Python 3.12,
Node 22, JDK 21, Go) into `~/actions-runner/self-made/_work/_tool`, about
2 GB, and the gate reuses them, so local checks then use CI's exact versions.

Only Projects CI uses the runner. The other workflows (MockPOS CI, Security
Audit, CodeQL, Docker, LaTeX studio) need Linux or Docker and stay on
GitHub-hosted runners, as do the public NoelKhan copies. Self-hosted runners
on public repos aren't safe.
