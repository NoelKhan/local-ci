# local-ci

Run Self-made's CI on your own machine (Linux, macOS or Windows) instead of
paying for GitHub Actions minutes. Self-made is private, so every Actions minute
it uses is billed against a 3,000-minute monthly allowance. Your machine is
free.

There are three parts:

| Part                           | What it does                                                                                                   |
| ------------------------------ | -------------------------------------------------------------------------------------------------------------- |
| **Gate** (`.husky/pre-push`)   | Before `git push`, checks every project the push changes and refuses the push if one fails.                    |
| **Sweep** (`local-ci sweep`)   | Checks any set of projects, or all of them, and writes a report.                                               |
| **Runner** (`local-ci runner`) | A self-hosted GitHub Actions runner on your machine. Projects CI runs on it, costing 0 minutes, while it's on. |

All three run [`scripts/ci/check_project.py`](../scripts/ci/check_project.py),
the same script Projects CI runs, so a local result and a GitHub result mean
the same thing. Everything is Python 3.9+ standard library: nothing to install
beyond Python, git and each project's own toolchain (Node, Java, ...).

## Commands

macOS, Linux, or Git Bash on Windows:

```bash
local-ci/bin/local-ci gate                 # projects changed since origin/master
local-ci/bin/local-ci sweep --all          # every project (about 170; takes hours)
local-ci/bin/local-ci sweep mockpos tech-forum
local-ci/bin/local-ci report               # latest report
local-ci/bin/local-ci doctor               # toolchain vs CI, disk, runner
local-ci/bin/local-ci runner status        # install | start | stop | status | uninstall
```

Windows PowerShell or cmd: use `local-ci\bin\local-ci.cmd` with the same
arguments, or run `py -3 local-ci\local_ci.py ...` directly.

Checks run Python in UTF-8 mode (`PYTHONUTF8=1`), because many project scripts
print characters like `α`, `→` or `⟩`, which Windows' default cp1252 console
encoding can't write. To run a project script by hand in a Windows console,
do the same: `$env:PYTHONUTF8=1` in PowerShell, `set PYTHONUTF8=1` in cmd, or
`python -X utf8 script.py`. Python 3.15 makes UTF-8 mode the default.

`make gate`, `make sweep P="a b"`, `make sweep-all` and `make doctor` do the
same from the repo root where `make` exists.

## When Projects CI runs

| event           | runner online (`var=local`) | runner offline                                   |
| --------------- | --------------------------- | ------------------------------------------------ |
| push / PR       | runs on the Mac, free       | skipped, 0 min (the pre-push gate was the check) |
| Dependabot PR   | GitHub-hosted, billed       | GitHub-hosted, billed                            |
| manual dispatch | as today (`runner` input)   | as today, billed                                 |

Hosted-only projects need GitHub-hosted machines, so push and PR runs drop
them (the step summary says so); see [Hosted-only projects](#hosted-only-projects).

## Everything stays inside the repo

local-ci writes only inside Self-made:

| Path                 | What's there                                                |
| -------------------- | ----------------------------------------------------------- |
| `.local-ci/work/`    | throwaway snapshots while checks run (deleted afterwards)   |
| `.local-ci/runner/`  | the self-hosted runner and its tool cache                   |
| `.local-ci/scratch/` | other sessions' temporary files (local-ci never touches it) |
| `local-ci/runs/`     | logs and reports                                            |

`.local-ci/` and `local-ci/runs/` are git-ignored.

## How a check runs

1. **Snapshot.** A throwaway sparse `git worktree` of the commit holds the root
   files, `scripts/` and the one project. Your working tree isn't used.
   Uncommitted edits, including another session's, can't change the result, and
   lint scripts that use `--fix` can't rewrite your files. A project that isn't
   in the commit yet is reported as skipped.
2. **Toolchain.** Checks run with CI's Python 3.12 from the runner's tool cache
   if it's there, else a Python 3.12/3.13 on the machine (the `py` launcher on
   Windows), never Anaconda's. Anaconda folders are dropped from PATH. Node 22,
   Go and JDK 21 come from the runner's tool cache when present. `doctor` shows
   any remaining differences from CI. On Apple silicon it uses arm64 even
   under an Intel (Rosetta) Python.
3. **Run.** `check_project.py <project>` runs with its own temp folder, a
   30-minute limit (like CI's job timeout; the whole process tree is stopped),
   and a log in `local-ci/runs/<run>/<project>.log`.
4. **Clean up.** The snapshot is deleted, along with its node_modules, venvs
   and builds. A project doesn't start if the disk has less than 8 GB free;
   it's marked `skip`. Ctrl-C stops every check and removes the snapshots.

Settings (environment variables):

| Variable               | Default            | Controls                                  |
| ---------------------- | ------------------ | ----------------------------------------- |
| `LOCAL_CI_JOBS`        | 3                  | projects checked at once                  |
| `LOCAL_CI_MIN_FREE_GB` | 8                  | minimum free disk before a project starts |
| `LOCAL_CI_TIMEOUT`     | 1800               | seconds per project                       |
| `LOCAL_CI_WORK`        | `.local-ci/work`   | where snapshots go                        |
| `LOCAL_CI_RUNNER_DIR`  | `.local-ci/runner` | where the runner lives                    |

## The pre-push gate

`git push` runs `local-ci gate <remote tip> <local tip>` for each ref (git runs
hooks with `sh` on every OS, Git for Windows included). A new branch is
compared with its merge-base with `origin/master`, and branch deletions are
skipped. Projects are chosen by `scripts/ci/changed_projects.py`, so the rules
match Projects CI: docs-only changes, `_archive/` and projects with their own
workflow (`.github/ci/projects-ci-skip.txt`) aren't checked, except a skipped
project that commits an executable `ci/run.sh`: the gate and sweeps still run
that (`--fast`), because it is the only check such a project gets on push. If nothing needs
checking, the push goes straight through. If the gate can't work out what
changed, it refuses the push.

## Projects with their own ci/run.sh

A project that tracks `ci/run.sh` at its own root is checked by that script
alone, instead of the stack detection in `scripts/ci/check_project.py`. The
pre-push gate and Projects CI both go through that script, so both run it:

- `bash ci/run.sh --fast` by default;
- `bash ci/run.sh` (the full run) when `PROJECT_CI_MODE=full` is set.

`--fast` must stay quick and must never start Docker or other services: the
gate runs it. Only the project-root `ci/run.sh` counts, not one in a subfolder.
If bash isn't on the machine, a notice is printed and the standard checks run
instead.

```bash
DRY_RUN=1 scripts/ci/check-project.sh mockpos   # shows: ci/run.sh --fast
PROJECT_CI_MODE=full scripts/ci/check-project.sh mockpos
```

### Running an app's ci/run.sh yourself

Projects with a `ci/run.sh`: ai-cloud-operations-hub, home-studio-app, mockpos,
research-docs-latex-studio, springboot-nexus-platform, tech-forum, and
streamlab. streamlab's is its own design (`make ci` in `streamlab/` runs it,
with its own `ci/lib.sh`, not the template below). It is in
`projects-ci-skip.txt`, so Projects CI leaves it out, but the gate and sweeps
still run its `ci/run.sh --fast` (see above).

```bash
cd mockpos
bash ci/run.sh --fast                 # the quick stages
bash ci/run.sh                        # full run (adds slow stages, Docker ones where the app has them)
STAGES=lint,unit bash ci/run.sh       # only the named stages (comma-separated)
```

Stage names differ per app; each app's `ci/run.sh` lists its own.

Each run writes `<app>/.ci/<YYYYmmdd-HHMMSS>/` with `report.json`, `report.md`
and one log per stage; `<app>/.ci/latest` points at the newest. Temp files go
to that run's `tmp/` folder (`TMPDIR`, `TMP` and `TEMP` point there), which is
removed when the run passes and kept when it fails. Stages are skipped when
less than 5 GB of disk is free (`CI_MIN_FREE_GB`). A run where nothing passed
or failed (every selected stage skipped, or `STAGES` matched no stage) fails
with `ci: nothing was checked`. A plain shell uses your PATH's node and python;
the gate supplies its own toolchain (CI's Python 3.12, Node 22, ...), so a run
by hand can differ from the gate's result.

research-docs-latex-studio's fast stages need `rg` (ripgrep). The gate drops
Anaconda from PATH, and Homebrew has no prebuilt ripgrep for this Mac (it would
build it from source), so the gate uses the official prebuilt binary in
`.local-ci/tools/bin/`. That folder sits in the main checkout, is shared by
every worktree, and goes first on the checks' PATH (`LOCAL_CI_TOOLS_BIN`
overrides it). To set it up or update it:

```bash
v=16.0.0 a=ripgrep-$v-x86_64-apple-darwin
mkdir -p .local-ci/tools/dl .local-ci/tools/bin
gh release download $v -R BurntSushi/ripgrep -p "$a.tar.gz*" -D .local-ci/tools/dl
(cd .local-ci/tools/dl && shasum -a 256 -c $a.tar.gz.sha256)
tar -xzf .local-ci/tools/dl/$a.tar.gz -C .local-ci/tools/bin --strip-components=1 $a/rg
```

Without it, research-docs' gate check fails with "nothing was checked". That's
deliberate: a pass would hide that nothing ran.

### The ci/lib.sh template

Every app's `ci/lib.sh` is a byte-for-byte copy of
[`local-ci/templates/ci-lib.sh`](templates/ci-lib.sh). Edit only the template
(its tests are `bash local-ci/templates/test-ci-lib.sh`), then copy it over each
app's `ci/lib.sh`. `local-ci doctor` reports any copy that differs.

## Cloud CI on request (free)

Published apps have a public NoelKhan copy where Actions minutes are free.
`cloud-ci.sh` runs that copy's `ci.yml` on demand:

```bash
scripts/publish/cloud-ci.sh <app> [--dry-run] [--yes] [--keep-branch]
```

It builds the same filtered copy `sync-public.sh` would, leak-scans the commits
the public `main` doesn't have yet, and prints the plan. After you confirm
(`--yes` skips the question), it pushes a temporary branch `ci/<sha12>` to the
**public** repo, dispatches `ci.yml` on it, watches the run, and downloads the
artifacts to `<app>/.ci/cloud-<run id>/`. `--dry-run` stops before the
confirmation and never pushes. The branch is deleted afterwards (unless
`--keep-branch`), and the run costs 0 billed minutes. GitHub can keep the
pushed commits reachable by their sha for a while after the branch is gone, so
only run it for content you are happy to have public.

### Hosted-only projects

martech-engineering-mastery, terraform-multicloud-portfolio and
video-slide-transcript-app need GitHub-hosted machines. They are not checked on
push, locally or on the runner. Check them by manual dispatch of Projects CI,
or, for terraform, with `cloud-ci.sh`.

### Billed fallbacks

Manual only, and billed to the private repo: a Projects CI dispatch on a
GitHub-hosted runner, the root `mockpos-ci.yml` and
`research-docs-latex-studio.yml` workflows. Prefer `ci/run.sh` or `cloud-ci.sh`.

## The self-hosted runner

```bash
local-ci/bin/local-ci runner install   # once: download (sha256-checked) and register
local-ci/bin/local-ci runner start     # start it and route Projects CI here
local-ci/bin/local-ci runner stop      # route Projects CI back to GitHub-hosted, stop it
```

`install` picks GitHub's runner build for the machine (macOS, Linux or Windows;
x64 or arm64), checks its sha256 against the release notes, and registers it
on the repo with the label `self-made`. The runner runs as a **plain background
process**, with no system service or login item. That way nothing lives outside
the repo and no admin rights are needed. (On macOS, a login item couldn't read
`~/Downloads` anyway.) The catch: **after a reboot or logout, run
`runner start` again.**

`projects-ci.yml` picks where to run from the repository variable
`PROJECTS_CI_RUNNER`:

- `local` sends jobs to `[self-hosted, self-made]`, any runner with that
  label, whatever its OS.
- Anything else, or no variable, sends them to `ubuntu-latest`.
- A manual run (`workflow_dispatch`) can pick a GitHub-hosted OS with its
  `runner` input: `ubuntu-latest`, `windows-latest` (billed x2) or
  `macos-latest` (billed x10).
- Dependabot runs always go to GitHub-hosted runners, so third-party dependency
  bumps never execute on your machine.

`start` flips the variable to `local` only once GitHub sees the runner online,
and `stop` flips it back first. **If the machine sleeps or shuts down while the
variable says `local`, jobs wait for it** (GitHub cancels them after 24 hours).
Run `runner stop` before a long shutdown. `doctor` and `runner status` warn
when the variable says `local` but the runner is offline.

The runner's environment (`.local-ci/runner/.env`, written by `start`) points
the setup actions' tool cache, and .NET's install folder, at
`.local-ci/runner/_work/_tool`, so they need no admin rights. It also leaves
Anaconda out of PATH and adds a job-start hook (`runner/job-started.sh`, or
`.ps1` on Windows) that refuses a job when the disk has under 5 GB free.
Self-hosted jobs use the machine's own Python 3.12/3.13, because setup-python
needs admin rights on macOS and Windows.

Only Projects CI uses the runner. The other workflows (MockPOS CI, Security
Audit, CodeQL, Docker, LaTeX studio) need Linux or Docker and stay on
GitHub-hosted runners, as do the public NoelKhan copies. Self-hosted runners
on public repos aren't safe.
