#!/usr/bin/env python3
"""Check one top-level project the way its own repo's CI would.

    python scripts/ci/check_project.py <project>            run the checks
    DRY_RUN=1 python scripts/ci/check_project.py <project>  only print the plan

Runs on Linux, macOS and Windows (PowerShell included) with only the Python
standard library (3.9+). Detects each stack inside the project and runs that
stack's own install/build/test commands: npm (typecheck/lint/test/build
scripts), Python (syntax check, plus pytest when the project has tests), Maven,
Gradle (wrapper only), Go, Cargo, .NET and shell scripts. Every check runs even
if an earlier one fails; the exit code is 1 if any failed.

The Python that runs this script is the one used for virtualenvs and the
syntax check, so run it with the Python you want checks to use.

A project that tracks its own ci/run.sh is checked by that script alone (bash
ci/run.sh --fast; with PROJECT_CI_MODE=full, bash ci/run.sh), instead of the
detection above. Without bash on the machine the standard checks run.

A folder with a .ci-skip file (first line = reason) is left out, along with
everything under it. Some projects' lint scripts use --fix, so a local run
can rewrite files (local-ci runs this in a throwaway snapshot to avoid that).
"""
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile

WINDOWS = os.name == "nt"
SKIP_DIRS = {"node_modules", ".next", "dist", "build", "vendor"}
NPM_SCRIPTS = ("typecheck", "lint", "test", "build")


def git(*args, cwd=None):
    out = subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE).stdout
    return out.decode("utf-8", "replace")


class Checker:
    def __init__(self, project):
        self.project = project
        self.root = git("rev-parse", "--show-toplevel").strip()
        self.dir = os.path.join(self.root, project)
        self.dry = os.environ.get("DRY_RUN", "0") == "1"
        self.failures = []
        self.ran = 0
        # All tracked files of the project, relative to it, with forward slashes.
        listing = git("ls-files", "-z", "--", ".", cwd=self.dir)
        self.files = [f for f in listing.split("\0") if f]

    # -- output -------------------------------------------------------------
    def summary(self, line):
        path = os.environ.get("GITHUB_STEP_SUMMARY")
        if path:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def run(self, label, cwd, cmd):
        """Run one check. cmd is an argv list, or a callable returning an exit code."""
        self.ran += 1
        if self.dry:
            shown = " ".join(cmd) if isinstance(cmd, list) else getattr(cmd, "__doc__", "") or "(steps)"
            rel = os.path.relpath(cwd, self.root).replace(os.sep, "/")
            print("  %-44s (in %s) %s" % (label, rel, shown))
            return
        print("::group::" + label, flush=True)
        try:
            rc = cmd() if callable(cmd) else call(cmd, cwd)
        except OSError as e:  # command not installed
            print("%s: %s" % (label, e), flush=True)
            rc = 127
        print("::endgroup::", flush=True)
        if rc != 0:
            self.failures.append(label)
            print("::error title=%s::%s failed (exit %d)" % (self.project, label, rc), flush=True)
            self.summary("- ❌ " + label)
        else:
            self.summary("- ✅ " + label)

    # -- file selection -----------------------------------------------------
    def tracked(self, *patterns):
        """Tracked files matching git-style patterns (`*` crosses `/`), never
        inside node_modules/.next/dist/build/vendor."""
        out = []
        for f in self.files:
            if SKIP_DIRS.intersection(f.split("/")[:-1]):
                continue
            if any(fnmatch.fnmatchcase(f, p) for p in patterns):
                out.append(f)
        return out

    def tracked_named(self, *names):
        return [f for f in self.tracked("*") if f.rsplit("/", 1)[-1] in names]

    def topmost_dirs(self, *names):
        dirs = sorted({dirname(f) for f in self.tracked_named(*names)})
        kept = []
        for d in dirs:
            if any(k == "." or (d + "/").startswith(k + "/") for k in kept):
                continue
            kept.append(d)
        return kept

    def has(self, rel):
        return os.path.exists(os.path.join(self.dir, rel))

    def ci_skip_dir(self, d):
        """The folder (d or a parent) holding a .ci-skip file, or None."""
        while True:
            if self.has(d + "/.ci-skip"):
                return d
            if d == ".":
                return None
            d = dirname(d)

    def ci_skipped(self, unit):
        d = self.ci_skip_dir(unit)
        if d is None:
            return False
        with open(os.path.join(self.dir, d, ".ci-skip"), encoding="utf-8") as fh:
            reason = fh.readline().strip()
        print("notice: skipping %s (.ci-skip in %s: %s)" % (unit, d, reason))
        self.summary("- ⏭️ %s skipped: %s" % (unit, reason))
        return True

    # -- stacks -------------------------------------------------------------
    def check_npm(self):
        workspaces = []
        for unit in sorted({dirname(f) for f in self.tracked_named("package.json")}):
            if self.ci_skipped(unit):
                continue
            if any(ws == "." or (unit + "/").startswith(ws + "/") for ws in workspaces):
                continue
            self.npm_unit(unit, workspaces)

    def npm_unit(self, unit, workspaces):
        pkg = os.path.join(self.dir, unit)
        try:
            with open(os.path.join(pkg, "package.json"), encoding="utf-8") as fh:
                meta = json.load(fh)
        except ValueError:
            self.failures.append("%s: invalid package.json" % unit)
            return
        scripts = meta.get("scripts") or {}
        present = [s for s in NPM_SCRIPTS if scripts.get(s)]
        is_ws = bool(meta.get("workspaces"))
        if is_ws:
            workspaces.append(unit)
        if not present and not is_ws:
            return
        npm = tool("npm")
        if os.path.exists(os.path.join(pkg, "package-lock.json")):
            self.run("npm ci (%s)" % unit, pkg, [npm, "ci", "--no-audit", "--no-fund"])
        else:
            self.run(
                "npm install (%s)" % unit, pkg, [npm, "install", "--no-audit", "--no-fund", "--package-lock=false"]
            )
        # Playwright suites need a browser; CI=true makes such configs run Chromium only.
        if "playwright test" in (scripts.get("test") or ""):
            self.run(
                "playwright install chromium (%s)" % unit,
                pkg,
                [tool("npx"), "playwright", "install", "--with-deps", "chromium"],
            )
        for s in present:
            self.run("npm run %s (%s)" % (s, unit), pkg, [npm, "run", s])
        if is_ws and not present:
            for s in ("typecheck", "test", "build"):
                self.run(
                    "npm run %s --workspaces (%s)" % (s, unit), pkg, [npm, "run", s, "--workspaces", "--if-present"]
                )

    def py_unit_of(self, path):
        u = dirname(path)
        while u != "." and not self.has(u + "/requirements.txt") and not self.has(u + "/pyproject.toml"):
            u = dirname(u)
        return u

    def check_python(self):
        if not self.tracked("*.py"):
            return
        py_files = [f for f in self.files if f.endswith(".py")]
        self.run("python syntax", self.dir, lambda: compile_all(self.dir, py_files))
        # Tests run per unit: the nearest folder (up to the project root) with its
        # own requirements.txt or pyproject.toml, each in a fresh virtualenv with
        # only its own dependencies, like a standalone repo's CI.
        tests = self.tracked("*/test_*.py", "test_*.py", "*/*_test.py")
        units = sorted({self.py_unit_of(t) for t in tests})
        for unit in units:
            if self.ci_skipped(unit):
                continue
            args = self.pytest_args(unit, units, tests)
            if args:
                self.py_unit(unit, args)

    def pytest_args(self, unit, units, tests):
        """Test folders of this unit (not files, so conftest.py collect_ignore
        applies), plus --ignore for nested units, which run on their own."""
        folders = set()
        for t in tests:
            if self.py_unit_of(t) != unit:
                continue
            if self.ci_skip_dir(dirname(t)) is not None:
                print("notice: skipping %s (.ci-skip)" % dirname(t), file=sys.stderr)
                continue
            folders.add(dirname(t if unit == "." else t[len(unit) + 1 :]))
        if not folders:
            return []
        args = sorted(folders)
        for other in units:
            if other != unit and unit == ".":
                args.append("--ignore=" + other)
            elif other != unit and other.startswith(unit + "/"):
                args.append("--ignore=" + other[len(unit) + 1 :])
        return args

    def py_unit(self, unit, args):
        udir = os.path.join(self.dir, unit)
        base = os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
        venv = os.path.join(base, "check-" + (self.project + "/" + unit).replace("/", "_").replace(".", "_"))
        vpy = os.path.join(venv, "Scripts", "python.exe") if WINDOWS else os.path.join(venv, "bin", "python")
        self.run("python venv (%s)" % unit, udir, [sys.executable, "-m", "venv", "--clear", venv])
        pip = [vpy, "-m", "pip", "install", "-q"]
        if os.path.exists(os.path.join(udir, "requirements.txt")):
            self.run("pip install -r requirements.txt (%s)" % unit, udir, pip + ["-r", "requirements.txt", "pytest"])
        elif os.path.exists(os.path.join(udir, "pyproject.toml")):
            self.run("pip install . (%s)" % unit, udir, pip + [".", "pytest"])
        else:
            self.run("pip install pytest (%s)" % unit, udir, pip + ["pytest"])

        def pytest_unit():
            """python -m pytest -q <test folders>"""
            rc = call([vpy, "-m", "pytest", "-q", *args], udir)
            return 0 if rc == 5 else rc  # 5: nothing collected (all skipped) is not a failure

        self.run("pytest (%s)" % unit, udir, pytest_unit)

    def check_other(self):
        self.check_maven()
        self.check_gradle()
        self.check_go()
        for unit in self.topmost_dirs("Cargo.toml"):
            if not self.ci_skipped(unit):
                self.run("cargo test (%s)" % unit, os.path.join(self.dir, unit), ["cargo", "test"])
        for proj in self.tracked("*.csproj"):
            if not self.ci_skipped(dirname(proj)):
                self.run("dotnet build (%s)" % proj, self.dir, ["dotnet", "build", proj, "--nologo"])

    def check_maven(self):
        for unit in self.topmost_dirs("pom.xml"):
            if not self.ci_skipped(unit):
                self.run("mvn verify (%s)" % unit, os.path.join(self.dir, unit), [tool("mvn"), "-B", "-ntp", "verify"])

    def check_gradle(self):
        for unit in self.topmost_dirs("build.gradle", "build.gradle.kts"):
            if self.ci_skipped(unit):
                continue
            wrapper = os.path.join(self.dir, unit, "gradlew.bat" if WINDOWS else "gradlew")
            if os.path.isfile(wrapper) and (WINDOWS or os.access(wrapper, os.X_OK)):
                self.run("gradle build (%s)" % unit, os.path.join(self.dir, unit), [wrapper, "build", "--no-daemon"])
            else:
                print("notice: %s uses Gradle without a wrapper (gradlew); skipped" % unit)

    def check_go(self):
        for unit in self.topmost_dirs("go.mod"):
            if self.ci_skipped(unit):
                continue
            udir = os.path.join(self.dir, unit)

            def go_steps(udir=udir):
                """go build ./... && go test ./..."""
                return call(["go", "build", "./..."], udir) or call(["go", "test", "./..."], udir)

            self.run("go build + test (%s)" % unit, udir, go_steps)

    def check_shell(self):
        scripts = [f for f in self.files if f.endswith(".sh")]
        if not scripts:
            return
        bash = find_bash()
        if not bash:
            print("notice: no bash on this machine; shell syntax check skipped")
            self.summary("- ⏭️ shell syntax skipped: no bash")
            return

        def syntax():
            """bash -n <each tracked .sh>"""
            rc = 0
            for s in scripts:
                rc = call([bash, "-n", s], self.dir) or rc
            return rc

        self.run("shell syntax", self.dir, syntax)

    def main(self):
        self.summary("### " + self.project)
        bash = find_bash()
        cmd = own_ci_command(self.files, os.environ, bash)
        if cmd:
            mode = "full" if "--fast" not in cmd else "--fast"
            self.run("ci/run.sh %s (%s)" % (mode, self.project), self.dir, cmd)
            return self.finish()
        if not bash and "ci/run.sh" in self.files:
            print("notice: %s has ci/run.sh but no bash here; using the standard checks" % self.project)
        self.check_npm()
        self.check_python()
        self.check_other()
        self.check_shell()
        return self.finish()

    def finish(self):
        if self.dry:
            return 0
        if self.ran == 0:
            print("No checks apply to %s (docs/content only)." % self.project)
            self.summary("- ℹ️ no code checks apply")
        if self.failures:
            print("\n%s: %d check(s) failed:" % (self.project, len(self.failures)))
            for f in self.failures:
                print("  - " + f)
            return 1
        print("%s: all %d check(s) passed" % (self.project, self.ran))
        return 0


def own_ci_command(files, env, bash):
    """The argv that runs the project's own ci/run.sh, or None if it has none
    (only the project-root ci/run.sh counts) or there is no bash to run it."""
    if "ci/run.sh" not in files or not bash:
        return None
    mode = [] if env.get("PROJECT_CI_MODE") == "full" else ["--fast"]
    return [bash, "ci/run.sh", *mode]


def find_bash(env=None, windows=None, which=shutil.which):
    """bash to run project scripts with. On Windows, skip the WSL launchers
    (System32\\bash.exe, WindowsApps\\bash.exe): they run a Linux distro, not
    Git Bash, and may have no distro installed at all."""
    env = os.environ if env is None else env
    windows = os.name == "nt" if windows is None else windows
    if not windows:
        return which("bash")
    for d in env.get("PATH", "").split(";"):
        found = d and which("bash", path=d)
        if not found:
            continue
        low = found.replace("/", "\\").lower()
        if "\\system32\\" in low or "\\windowsapps\\" in low:
            continue
        return found
    return None


def dirname(path):
    return path.rsplit("/", 1)[0] if "/" in path else "."


def tool(name):
    """Resolve a command (npm -> npm.cmd on Windows) so it runs without a shell."""
    return shutil.which(name) or name


def call(cmd, cwd):
    sys.stdout.flush()
    return subprocess.call([tool(cmd[0]), *cmd[1:]], cwd=cwd)


def compile_all(cwd, files):
    """python -m py_compile <every tracked .py>, in batches (Windows argv limit)."""
    rc = 0
    for i in range(0, len(files), 200):
        rc = call([sys.executable, "-m", "py_compile", *files[i : i + 200]], cwd) or rc
    return rc


def main(argv):
    project = argv[1] if len(argv) > 1 else os.environ.get("PROJECT", "")
    if not project:
        print("usage: check_project.py <project>", file=sys.stderr)
        return 2
    os.chdir(git("rev-parse", "--show-toplevel").strip())
    if not os.path.isdir(project):
        print("no such project: " + project, file=sys.stderr)
        return 2
    os.environ["CI"] = "true"
    # UTF-8 mode for every Python the checks start: on Windows, output piped to
    # a file or test runner otherwise uses cp1252, so scripts printing α or →
    # die with UnicodeEncodeError. A no-op on Linux and macOS.
    os.environ.setdefault("PYTHONUTF8", "1")
    return Checker(project.strip("/\\")).main()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
