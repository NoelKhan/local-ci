# local-ci

Check the projects a push changes on your own machine, before the push leaves it.

`git push` runs each changed project's checks in a clean copy of the commit. If one fails, the push is refused. It
costs no CI minutes, needs no config for most repositories, and has no dependencies beyond Python 3.9+ and git.

```text
$ git push
[local-ci] gate: 2 project(s) at 3f9c1a2b, 3 at a time; logs in .local-ci/runs/20261223-101500-gate
[local-ci] pass apps/web (41s)
[local-ci] fail apps/api (12s)
[local-ci]   | apps/api | fail | 12s | pytest (.) |
[local-ci] push refused (local-ci report shows why)
```

## Install

```bash
git clone https://github.com/NoelKhan/local-ci ~/tools/local-ci
ln -s ~/tools/local-ci/bin/local-ci /usr/local/bin/local-ci   # or any folder on your PATH

cd your-repo
local-ci projects        # what it will check
local-ci sweep --all     # try it on the last commit
local-ci hook install    # check on every push
```

On Windows, call `bin\local-ci.cmd` from PowerShell or cmd. The hook runs under Git for Windows' own `sh`.

You can also commit a copy inside your repository. It then checks that repository, whichever folder you call it from.

## What counts as a project

- A repository with a build file at its root (`package.json`, `pyproject.toml`, `go.mod`, ...) is one project.
- Otherwise each top-level folder is a project, except `docs`, `scripts`, `logs` and names starting with `.` or `_`.
- For anything else, add `local-ci.json` at the root. Every setting is optional:

```json
{
  "projects": ["apps/*", "libs/*"],
  "ignore": ["apps/legacy"],
  "shared": ["package.json", "libs/common"],
  "base": "origin/main"
}
```

`shared` paths are present in every project's clean copy, and changing one checks every project. **A project that uses
a sibling folder not listed there fails**, because that folder isn't in its copy. `base` is what a new branch is
compared with; by default it is the remote's default branch.

Changes to Markdown and `LICENSE` files don't trigger a check. The settings are read from your working tree, not from
the commit being checked.

## What a check runs

If the project has its own `ci/run.sh`, only `bash ci/run.sh --fast` runs (`PROJECT_CI_MODE=full` drops `--fast`).
Otherwise local-ci looks at the files and runs:

| Found                             | Runs                                                                 |
| --------------------------------- | -------------------------------------------------------------------- |
| `package.json`                    | `npm ci`, then its `typecheck`, `lint`, `test` and `build` scripts   |
| `*.py`                            | a syntax check, then pytest in a fresh virtualenv if there are tests |
| `go.mod`, `Cargo.toml`, `pom.xml` | `go build` and `go test`, `cargo test`, `mvn verify`                 |
| `gradlew`, `*.csproj`, `*.sh`     | `gradlew build`, `dotnet build`, `bash -n`                           |

A folder with a `.ci-skip` file is left out; its first line should say why. Only npm is supported for JavaScript, not
pnpm or yarn: give those projects a `ci/run.sh`.

## How it stays out of your way

1. **Clean copy.** Each check gets a throwaway sparse `git worktree` of the commit: root files, `scripts/`, the shared
   paths and that one project. Uncommitted edits can't change the result, and `lint --fix` can't rewrite your files.
2. **Toolchain.** It uses your own Python, Node, Go and so on, but never Anaconda's. `local-ci doctor` shows what it found.
3. **Limits.** Three checks at once, 30 minutes each. A check doesn't start with less than 8 GB of disk free: it is marked
   `skip`, and **a skip does not refuse the push**.
4. **Clean up.** The copy and everything installed in it are deleted. Reports and logs stay in `.local-ci/`, which
   ignores itself in git.

| Variable               | Default          | Controls                                  |
| ---------------------- | ---------------- | ----------------------------------------- |
| `LOCAL_CI_JOBS`        | 3                | projects checked at once                  |
| `LOCAL_CI_MIN_FREE_GB` | 8                | minimum free disk before a project starts |
| `LOCAL_CI_TIMEOUT`     | 1800             | seconds per project                       |
| `LOCAL_CI_WORK`        | `.local-ci/work` | where the clean copies go                 |

**Checks run your project's code with your user's rights.** There is no sandbox, so don't point it at code you
wouldn't run yourself.

`hook install` won't replace an existing `pre-push` hook or touch a repository that uses husky. It prints the one line to
add instead.

## Optional: a self-hosted runner for private repositories

```bash
local-ci runner install   # once: download GitHub's runner, check its sha256, register it
local-ci runner start     # start it, then set the variable LOCAL_CI_RUNNER to "local"
local-ci runner stop      # set it back to "hosted" and stop the runner
```

Let your workflow follow the variable:

```yaml
runs-on: ${{ fromJSON(vars.LOCAL_CI_RUNNER == 'local' && '["self-hosted","local-ci"]' || '"ubuntu-latest"') }}
```

It needs the `gh` CLI and runs as a plain background process inside `.local-ci/runner`, so start it again after a reboot.
If the machine sleeps while the variable says `local`, jobs wait for it. **Installing refuses public repositories**, where
anyone's pull request could run code on your machine. To rename the label or variable, add
`"runner": {"label": "...", "variable": "..."}` to `local-ci.json`.

## A template for ci/run.sh

[`templates/ci-lib.sh`](templates/ci-lib.sh) gives a `ci/run.sh` named stages, timings, a disk check and Markdown and
JSON reports. Copy it to `ci/lib.sh`; this repository's own [`ci/run.sh`](ci/run.sh) is an example.
It is tested on Linux and macOS. Under Git Bash on Windows, open the run's dated folder: `.ci/latest` is not kept up to date.

## Where it comes from

It guards pushes to a private repository of about 190 projects, where it has run since December 2026. Using it in other
repositories is new, so expect rough edges there and please report them. See the [roadmap](ROADMAP.md).

MIT licensed.
