#!/usr/bin/env python3
"""local-ci: check the projects a push changes on this machine, before pushing.

    local-ci gate [<base> [<head>]]    check the projects changed between two
                                       commits (default: merge-base with the
                                       remote's default branch .. HEAD)
    local-ci sweep --all | <project>...  check any projects (the deep scan)
    local-ci projects                  list the projects it sees
    local-ci report [<run-id>]         print the latest (or a named) report
    local-ci hook install|remove       run the gate on every git push
    local-ci doctor                    toolchain, disk, runner state
    local-ci runner install|start|stop|status|uninstall
                                       a self-hosted GitHub Actions runner

Linux, macOS and Windows (PowerShell, cmd or Git Bash), Python 3.9+ standard
library only. Every check runs check_project.py in a throwaway sparse worktree
of the commit, so uncommitted edits never change the result and lint --fix
never touches your files. Everything local-ci writes stays inside the
repository it checks, under .local-ci/ (ignored).

Env: LOCAL_CI_JOBS (3), LOCAL_CI_MIN_FREE_GB (8), LOCAL_CI_TIMEOUT (1800 s per
project), LOCAL_CI_WORK (.local-ci/work), LOCAL_CI_RUNNER_DIR (.local-ci/runner).
"""
import concurrent.futures
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import zipfile

# Git exports GIT_DIR (and friends) to hooks; with them set, rev-parse
# --show-toplevel answers for the wrong folder.
for _v in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_COMMON_DIR"):
    os.environ.pop(_v, None)

WINDOWS = os.name == "nt"
MACOS = sys.platform == "darwin"
HOME = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HOME)
import projects as project_finder  # noqa: E402  (beside this file)


def toplevel(path):
    p = subprocess.run(
        ["git", "-C", path, "rev-parse", "--show-toplevel"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    return os.path.normpath(p.stdout.strip()) if p.returncode == 0 else None  # git prints D:/a/b on Windows


def find_root():
    """(repository to check, whether local-ci is part of it). A copy inside a
    repository checks that repository from any folder; a clone of its own
    checks the repository you are standing in."""
    home = toplevel(HOME)
    if home and os.path.realpath(home) != os.path.realpath(HOME):
        return home, True
    here = toplevel(os.getcwd())
    if not here:
        raise SystemExit("local-ci: run this inside a git repository")
    return here, False


ROOT, VENDORED = find_root()
try:
    CONFIG = project_finder.load_config(ROOT)
except project_finder.ConfigError as _e:
    raise SystemExit("local-ci: %s" % _e)
STATE = os.path.join(ROOT, ".local-ci")
WORK = os.environ.get("LOCAL_CI_WORK") or os.path.join(STATE, "work")
RUNNER_DIR = os.environ.get("LOCAL_CI_RUNNER_DIR") or os.path.join(STATE, "runner")
TOOL_CACHE = os.path.join(RUNNER_DIR, "_work", "_tool")


def git_common_dir():
    """The main checkout's .git, shared by every worktree."""
    out = subprocess.run(
        ["git", "-C", ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    return os.path.normpath(out.stdout.strip())


# Tools the checks need that this machine lacks outside Anaconda (e.g. rg), shared
# by all worktrees: <main checkout>/.local-ci/tools/bin, first on the checks' PATH.
TOOLS_BIN = os.environ.get("LOCAL_CI_TOOLS_BIN") or os.path.join(
    os.path.dirname(git_common_dir()), ".local-ci", "tools", "bin"
)
RUNS = os.path.join(HOME if VENDORED else STATE, "runs")
JOBS = int(os.environ.get("LOCAL_CI_JOBS", "3"))
MIN_FREE_GB = int(os.environ.get("LOCAL_CI_MIN_FREE_GB", "8"))
TIMEOUT = int(os.environ.get("LOCAL_CI_TIMEOUT", "1800"))
RUNNER_VERSION = os.environ.get("LOCAL_CI_RUNNER_VERSION", "2.338.2")
VAR = CONFIG["runner"]["variable"]
LABEL = CONFIG["runner"]["label"]
ARCH = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower(), "x64")
if MACOS and ARCH == "x64":
    # An Intel Python under Rosetta reports x86_64 on Apple silicon; the runner and
    # its tool cache are arm64 there.
    _t = subprocess.run(
        ["sysctl", "-n", "sysctl.proc_translated"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
    )
    if _t.stdout.strip() == "1":
        ARCH = "arm64"

# A repository that carries local-ci can bring its own project list and checker in
# scripts/ci (Self-made does, shared with its GitHub workflow). Others get the ones here.
SCRIPTS_CI = os.path.join(ROOT, "scripts", "ci")
OWN_SCRIPTS = VENDORED and all(
    os.path.exists(os.path.join(SCRIPTS_CI, f)) for f in ("changed_projects.py", "check_project.py")
)
if OWN_SCRIPTS:
    sys.path.insert(0, SCRIPTS_CI)
    import changed_projects  # noqa: E402
else:
    changed_projects = project_finder.ProjectFinder(ROOT, CONFIG)


def say(msg):
    print("[local-ci] " + msg, flush=True)


def git(*args, cwd=ROOT, check=True):
    p = subprocess.run(["git", *args], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if check and p.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), p.stderr.strip()))
    return p.stdout.strip()


def free_gb(path=None):
    path = path or ROOT
    while not os.path.exists(path):
        path = os.path.dirname(path)
    return int(shutil.disk_usage(path).free / 2**30)


# --- toolchain ---------------------------------------------------------------
def conda(path):
    return re.search(r"[\\/](ana|mini)conda3[\\/]", path or "") is not None


def py_version_ok(py):
    try:
        out = subprocess.run(
            [py, "-c", "import sys; print(sys.executable); sys.exit(sys.version_info < (3, 9))"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def windows_python():
    """A 3.12/3.13 from the py launcher, if any."""
    if not shutil.which("py"):
        return None
    for v in ("-3.12", "-3.13"):
        try:
            real = subprocess.run(
                ["py", v, "-c", "import sys; print(sys.executable)"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            ).stdout.strip()
        except OSError:
            continue
        if real and not conda(real):
            return real
    return None


def path_python():
    """python3.12/3.13/python3/python on PATH (and Homebrew's on macOS), never Anaconda's."""
    extra = ["/usr/local/bin", "/opt/homebrew/bin"] if MACOS else []
    for n in ("python3.12", "python3.13", "python3", "python"):
        for p in [shutil.which(n)] + [os.path.join(d, n) for d in extra]:
            if p and os.path.exists(p) and not conda(p) and py_version_ok(p):
                return p
    return None


def pick_python():
    """The Python checks run with: CI's 3.12 from the runner's tool cache if
    present, else a 3.12/3.13 on this machine, never Anaconda's."""
    exe = "python.exe" if WINDOWS else "bin/python3.12"
    cached = sorted(glob.glob(os.path.join(TOOL_CACHE, "Python", "3.12.*", ARCH, exe)))
    found = (cached[-1] if cached else None) or (windows_python() if WINDOWS else None) or path_python()
    if found:
        return found
    if not conda(sys.executable):
        return sys.executable
    raise SystemExit("local-ci: no Python 3.9+ outside Anaconda found")


def newest(pattern):
    hits = sorted(glob.glob(pattern))
    return hits[-1] if hits else None


def java_home():
    pats = [os.path.join(TOOL_CACHE, "Java_Temurin-Hotspot_jdk", "21.*", ARCH)]
    if MACOS:
        pats = [p + "/Contents/Home" for p in pats] + [
            "/usr/local/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home",
            "/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home",
        ]
    elif not WINDOWS:
        pats += ["/usr/lib/jvm/*21*"]
    for p in pats:
        hit = newest(p)
        if hit and os.path.exists(os.path.join(hit, "bin", "java.exe" if WINDOWS else "java")):
            return hit
    return os.environ.get("JAVA_HOME")


def check_env():
    """Environment for checks: no Anaconda on PATH, .local-ci/tools/bin first,
    CI's Node/Go/JDK when cached."""
    env = dict(os.environ)
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p and not conda(p)]
    node = newest(os.path.join(TOOL_CACHE, "node", "22.*", ARCH))
    go = newest(os.path.join(TOOL_CACHE, "go", "*", ARCH))
    front = [TOOLS_BIN] if os.path.isdir(TOOLS_BIN) else []
    if node:
        front.append(node if WINDOWS else os.path.join(node, "bin"))
    if go:
        front.append(os.path.join(go, "bin"))
    jh = java_home()
    if jh:
        env["JAVA_HOME"] = jh
        front.append(os.path.join(jh, "bin"))
    env["PATH"] = os.pathsep.join(front + parts)
    env.pop("RUNNER_TEMP", None)
    env["CI"] = "true"
    return env


def describe_toolchain(py, env):
    def ver(cmd):
        try:
            p = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
            return p.stdout.strip().splitlines()[0] if p.returncode == 0 and p.stdout.strip() else "none"
        except (OSError, subprocess.TimeoutExpired, IndexError):
            return "none"

    def find(name):
        return shutil.which(name, path=env["PATH"]) or name

    pyv = ver([py, "-c", "import platform,sys;print(sys.version.split()[0],platform.machine())"])
    node = ver([find("node"), "-p", "process.version+' '+process.arch"])
    java = ver([find("java"), "-version"])
    java = (re.findall(r'"([^"]+)"', java) or [java])[0]
    go = ver([find("go"), "env", "GOVERSION"])
    dotnet = ver([find("dotnet"), "--version"])
    return "python %s; node %s; java %s; go %s; dotnet %s" % (pyv, node, java, go, dotnet)


# --- snapshots -----------------------------------------------------------------
_SNAPSHOT_LOCK = threading.Lock()


def sparse_patterns(project):
    """Root files, scripts/, the "shared" paths and the project itself."""
    if project == ".":
        return "/*\n"
    keep = ["scripts/"] + CONFIG["shared"] + [project + "/"]
    return "/*\n!/*/\n" + "".join("/%s\n" % k for k in keep)


def ensure_state():
    """Create .local-ci/, hidden from git status if the repository doesn't ignore it already."""
    os.makedirs(STATE, exist_ok=True)
    if subprocess.run(["git", "check-ignore", "-q", ".local-ci/x"], cwd=ROOT).returncode != 0:
        with open(os.path.join(STATE, ".gitignore"), "w", encoding="utf-8") as fh:
            fh.write("*\n")


def slug(project):
    """The project's name in log file and folder names."""
    return "root" if project == "." else project.replace("/", "__")


def snapshot_create(commit, project, path):
    # Parallel jobs share .git/config; two writers at once fail with "could not
    # lock config file", so set the worktree up one job at a time.
    with _SNAPSHOT_LOCK:
        git("worktree", "add", "--quiet", "--detach", "--no-checkout", path, commit)
        # Per-worktree sparse config, so the main checkout stays a full checkout.
        git("config", "extensions.worktreeConfig", "true")
        git("config", "--worktree", "core.sparseCheckout", "true", cwd=path)
    sparse = git("rev-parse", "--git-path", "info/sparse-checkout", cwd=path)
    sparse = sparse if os.path.isabs(sparse) else os.path.join(path, sparse)
    os.makedirs(os.path.dirname(sparse), exist_ok=True)
    with open(sparse, "w", encoding="utf-8") as fh:
        fh.write(sparse_patterns(project))
    git("-c", "advice.detachedHead=false", "checkout", "--quiet", "--detach", commit, cwd=path)


def rmtree(path):
    def unlock(func, p, _exc):  # Windows: read-only files (git objects, npm)
        os.chmod(p, stat.S_IWRITE)
        func(p)

    shutil.rmtree(path, onerror=unlock)


def inside(dest, names):
    """Archive member names, refusing any that would land outside dest."""
    root = os.path.realpath(dest)
    for name in names:
        target = os.path.realpath(os.path.join(root, name))
        if os.path.commonpath([root, target]) != root:
            raise SystemExit("refusing archive member outside %s: %s" % (dest, name))
    return list(names)


def snapshot_remove(path):
    if os.path.isdir(path):
        git("worktree", "remove", "--force", path, check=False)
        if os.path.isdir(path):
            rmtree(path)
    git("worktree", "prune", check=False)


# --- running checks ------------------------------------------------------------
PROCS = set()
PROCS_LOCK = threading.Lock()


def kill_tree(p):
    if p.poll() is not None:
        return
    if WINDOWS:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    else:
        try:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def run_logged(cmd, cwd, env, log, timeout):
    """Run cmd as its own process group with output appended to log; returns
    the exit code, 124 on timeout."""
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
    with open(log, "a", encoding="utf-8", errors="replace") as out:
        p = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw
        )
        with PROCS_LOCK:
            PROCS.add(p)
        try:
            return p.wait(timeout)
        except subprocess.TimeoutExpired:
            kill_tree(p)
            return 124
        finally:
            with PROCS_LOCK:
                PROCS.discard(p)


def check_one(run_dir, run_id, commit, project, py, env):
    """Check one project in its own snapshot; returns (status, seconds, note)."""
    base = os.path.join(run_dir, slug(project))
    if (
        subprocess.run(
            ["git", "cat-file", "-e", "%s:%s" % (commit, "" if project == "." else project)], cwd=ROOT
        ).returncode
        != 0
    ):
        say("skip %s (not in that commit)" % project)
        return "skip", 0, "not in %s (uncommitted?)" % commit[:8]
    free = free_gb(WORK)
    if free < MIN_FREE_GB:
        say("skip %s (only %d GB free)" % (project, free))
        return "skip", 0, "disk: %d GB free < %d GB" % (free, MIN_FREE_GB)
    work = os.path.join(WORK, run_id, slug(project))
    src = os.path.join(work, "src")
    tmp = os.path.join(work, "tmp")
    os.makedirs(tmp, exist_ok=True)
    start = time.time()
    say("start " + project)
    try:
        try:
            snapshot_create(commit, project, src)
        except RuntimeError as e:
            with open(base + ".log", "a", encoding="utf-8") as fh:
                fh.write(str(e) + "\n")
            return "fail", 0, "snapshot failed"
        penv = dict(env, TMPDIR=tmp, TMP=tmp, TEMP=tmp, GITHUB_STEP_SUMMARY=base + ".summary")
        checker = os.path.join(HOME, "check_project.py")
        if OWN_SCRIPTS:
            checker = os.path.join(src, "scripts", "ci", "check_project.py")
            if not os.path.exists(checker):  # commits from before the Python checker
                checker = os.path.join(SCRIPTS_CI, "check_project.py")
        rc = run_logged([py, checker, project], src, penv, base + ".log", TIMEOUT)
    finally:
        snapshot_remove(src)
        if os.path.isdir(work):
            rmtree(work)
    secs = int(time.time() - start)
    if rc == 0:
        status, note = "pass", ""
    else:
        status = "fail"
        with open(base + ".log", encoding="utf-8", errors="replace") as fh:
            steps = re.findall(r"::error title=[^:]*::(.*?) failed \(exit \d+\)", fh.read())
        note = "; ".join(steps) or "exit %d" % rc
        if rc == 124:
            note = "timeout after %ds%s" % (TIMEOUT, "; " + note if steps else "")
    say("%s %s (%ds)" % (status, project, secs))
    return status, secs, note


def run_projects(label, commit, projects):
    """Check projects in parallel and write runs/<id>/report.md; True if none failed."""
    commit = git("rev-parse", "--verify", commit + "^{commit}")
    sha = commit[:8]
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + label
    run_dir = os.path.join(RUNS, run_id)
    ensure_state()
    os.makedirs(run_dir, exist_ok=True)
    with open(os.path.join(RUNS, "latest.txt"), "w", encoding="utf-8") as fh:
        fh.write(run_id + "\n")
    py = pick_python()
    env = check_env()
    toolchain = describe_toolchain(py, env)
    say(
        "%s: %d project(s) at %s, %d at a time; logs in %s"
        % (label, len(projects), sha, JOBS, os.path.relpath(run_dir, ROOT))
    )
    say("toolchain: " + toolchain)
    results = {}
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=JOBS)
    try:
        futures = {pool.submit(check_one, run_dir, run_id, commit, p, py, env): p for p in projects}
        for f in concurrent.futures.as_completed(futures):
            p = futures[f]
            try:
                results[p] = f.result()
            except Exception as e:  # a crash in one project must not hide the others
                results[p] = ("fail", 0, "local-ci error: %s" % e)
    except KeyboardInterrupt:
        say("interrupted; stopping checks and removing snapshots")
        pool.shutdown(wait=False, cancel_futures=True)
        with PROCS_LOCK:
            for p in list(PROCS):
                kill_tree(p)
        raise
    finally:
        pool.shutdown(wait=True)
        if os.path.isdir(os.path.join(WORK, run_id)):
            rmtree(os.path.join(WORK, run_id))
        git("worktree", "prune", check=False)

    counts = {"pass": 0, "fail": 0, "skip": 0}
    lines = [
        "# local-ci %s at %s" % (label, sha),
        "",
        "Run %s on %s. Toolchain: %s." % (run_id, platform.platform(terse=True), toolchain),
        "",
        "| Project | Result | Time | Failed steps / note |",
        "| --- | --- | --- | --- |",
    ]
    for p in projects:
        status, secs, note = results.get(p, ("fail", 0, "no result"))
        counts[status] += 1
        lines.append("| %s | %s | %ds | %s |" % (p, status, secs, note))
    lines += [
        "",
        "**%(pass)d passed, %(fail)d failed, %(skip)d skipped.** Logs: `<project>.log` in this folder." % counts,
    ]
    with open(os.path.join(run_dir, "report.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    say(
        "%s: %d passed, %d failed, %d skipped. Report: %s"
        % (
            label,
            counts["pass"],
            counts["fail"],
            counts["skip"],
            os.path.relpath(os.path.join(run_dir, "report.md"), ROOT),
        )
    )
    for line in lines:
        if "| fail |" in line:
            say("  " + line)
    return counts["fail"] == 0


# --- commands ------------------------------------------------------------------
def default_base():
    """The branch pushes are compared with, or None in a repository with no remote."""
    if CONFIG["base"]:
        return CONFIG["base"]
    head = git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", check=False)
    for name in (head, "origin/main", "origin/master"):
        if name and git("rev-parse", "--verify", "--quiet", name + "^{commit}", check=False):
            return name
    return None


def fork_point(head):
    """Where head left the default branch; "" (check everything) if there is nothing to compare with."""
    base = default_base()
    return git("merge-base", base, head, check=False) if base else ""


def cmd_gate(args):
    head = args[1] if len(args) > 1 else "HEAD"
    base = args[0] if args else fork_point(head)
    os.chdir(ROOT)
    try:
        projects = changed_projects.select(changed_projects.changed(base, head), local=True)
    except (SystemExit, Exception) as e:
        say("gate: could not list changed projects (%s); refusing to pass" % e)
        return 2
    if not projects:
        say(
            "gate: no project checks needed for %s..%s"
            % (git("rev-parse", "--short", base) if base else "(start)", git("rev-parse", "--short", head))
        )
        return 0
    return 0 if run_projects("gate", head, projects) else 1


def cmd_sweep(args):
    if not args:
        print("usage: local-ci sweep --all | <project>...", file=sys.stderr)
        return 2
    os.chdir(ROOT)
    projects = changed_projects.all_projects() if args[0] == "--all" else list(args)
    if args[0] == "--all":
        projects = changed_projects.select(projects, local=True)
    return 0 if run_projects("sweep", "HEAD", projects) else 1


def cmd_projects(_args):
    os.chdir(ROOT)
    for p in changed_projects.select(changed_projects.all_projects(), local=True):
        print(p)
    return 0


HOOK_MARK = "# Installed by local-ci"


def cmd_hook(args):
    if args not in (["install"], ["remove"]):
        print("usage: local-ci hook install|remove", file=sys.stderr)
        return 2
    line = '"%s/bin/local-ci" pre-push' % HOME.replace(os.sep, "/")
    if git("config", "core.hooksPath", check=False):
        print("hook: this repository sets core.hooksPath (husky or similar), so edit its pre-push hook yourself:")
        print("    " + line)
        return 1
    path = os.path.join(git_common_dir(), "hooks", "pre-push")
    ours = False
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            ours = HOOK_MARK in fh.read()
        if not ours:
            print("hook: %s exists and isn't local-ci's; left alone. To use both, add this line to it:" % path)
            print("    " + line)
            return 1
    if args == ["remove"]:
        if ours:
            os.remove(path)
        print("hook: removed" if ours else "hook: not installed")
        return 0
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("#!/bin/sh\n%s: check the projects this push changes.\nexec %s\n" % (HOOK_MARK, line))
    os.chmod(path, 0o755)
    print("hook: installed. git push now runs the gate first (git push --no-verify skips it once)")
    return 0


def cmd_pre_push(_args):
    """git's pre-push hook: one "<local ref> <local sha> <remote ref> <remote sha>" line per ref."""
    status = 0
    for line in sys.stdin.read().splitlines():
        _, local, _, remote = line.split()
        if not local.strip("0"):
            continue  # deleting a branch
        known = remote.strip("0") and git("rev-parse", "--verify", "--quiet", remote + "^{commit}", check=False)
        status = max(status, cmd_gate([remote if known else fork_point(local), local]))
    if status:
        say("push refused (local-ci report shows why)")
    return status


def cmd_report(args):
    run_id = args[0] if args else None
    if not run_id:
        latest = os.path.join(RUNS, "latest.txt")
        if not os.path.exists(latest):
            print("no runs yet", file=sys.stderr)
            return 1
        with open(latest, encoding="utf-8") as fh:
            run_id = fh.read().strip()
    path = os.path.join(RUNS, run_id, "report.md")
    if not os.path.exists(path):
        print("no report at " + path, file=sys.stderr)
        return 1
    with open(path, encoding="utf-8") as fh:
        sys.stdout.write(fh.read())
    return 0


def lib_drift(root):
    """Tracked <app>/ci/lib.sh template copies whose bytes differ from the
    template. A copy is a lib.sh whose header line (line 2) matches the
    template's; a project's own lib.sh (streamlab's) is left alone."""
    template = os.path.join(root, "local-ci", "templates", "ci-lib.sh")
    if not os.path.isfile(template):
        return []
    with open(template, "rb") as f:
        want = f.read()
    header = want.split(b"\n")[1] if want.count(b"\n") > 1 else want
    out = subprocess.run(["git", "ls-files", "*/ci/lib.sh"], cwd=root, stdout=subprocess.PIPE, text=True).stdout
    drifted = []
    for path in out.splitlines():
        try:
            with open(os.path.join(root, path), "rb") as f:
                have = f.read()
            if have == want:
                continue
            if header not in have.split(b"\n")[1:2]:
                continue
        except OSError:
            pass
        drifted.append(path)
    return drifted


def cmd_doctor(_args):
    py = pick_python()
    env = check_env()
    print("aims for:    python 3.12, node 22, java 21 (temurin), go stable, rust stable, dotnet 8+10")
    print("found:       " + describe_toolchain(py, env))
    print("machine:     %s %s" % (platform.platform(terse=True), ARCH))
    print("disk:        %d GB free (checks stop below %d GB)" % (free_gb(), MIN_FREE_GB))
    for tool, what in (("go", "Go"), ("cargo", "Rust"), ("mvn", "Maven"), ("dotnet", ".NET")):
        if not shutil.which(tool, path=env["PATH"]):
            print("note:        no %s here (%s projects fail their check here)" % (tool, what))
    for path in lib_drift(ROOT):
        print("drift:       %s differs from local-ci/templates/ci-lib.sh" % path)
    if not VENDORED and not os.path.exists(os.path.join(RUNNER_DIR, ".runner")):
        print("runner:      not installed (optional)")
        return 0
    return Runner().status()


def descendants(pid):
    """All descendant pids of pid (POSIX, via ps)."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid="], stdout=subprocess.PIPE, text=True).stdout
    children = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, todo = [], [pid]
    while todo:
        for c in children.get(todo.pop(), []):
            found.append(c)
            todo.append(c)
    return found


# --- self-hosted runner ----------------------------------------------------------
class Runner:
    """GitHub's actions/runner, kept in .local-ci/runner and run as a plain
    background process (no service or login item, so nothing lives outside the
    repo and no admin rights are needed). Start it again after a reboot."""

    def __init__(self):
        self.dir = RUNNER_DIR
        self.pidfile = os.path.join(self.dir, ".local-ci.pid")
        self.repo = os.environ.get("LOCAL_CI_REPO") or self.gh(
            "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"
        )
        self.name = os.environ.get("LOCAL_CI_RUNNER_NAME") or socket.gethostname().split(".")[0] + "-" + LABEL

    def gh(self, *args, check=True):
        if not shutil.which("gh"):
            raise SystemExit("runner: needs the GitHub CLI, gh (https://cli.github.com)")
        p = subprocess.run(["gh", *args], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if check and p.returncode != 0:
            raise SystemExit("runner: gh %s failed: %s" % (" ".join(args[:2]), p.stderr.strip() or p.stdout.strip()))
        return p.stdout.strip() if p.returncode == 0 else None

    def installed(self):
        return os.path.exists(os.path.join(self.dir, ".runner"))

    def script(self, name):
        return os.path.join(self.dir, name + (".cmd" if WINDOWS else ".sh"))

    # routing variable (REST API: older gh has no `gh variable`)
    def route(self):
        return (
            self.gh("api", "repos/%s/actions/variables/%s" % (self.repo, VAR), "-q", ".value", check=False) or "unset"
        )

    def set_route(self, value):
        if self.route() == "unset":
            self.gh(
                "api",
                "-X",
                "POST",
                "repos/%s/actions/variables" % self.repo,
                "-f",
                "name=" + VAR,
                "-f",
                "value=" + value,
            )
        else:
            self.gh(
                "api",
                "-X",
                "PATCH",
                "repos/%s/actions/variables/%s" % (self.repo, VAR),
                "-f",
                "name=" + VAR,
                "-f",
                "value=" + value,
            )
        print("runner: %s=%s (CI -> %s)" % (VAR, value, "this machine" if value == "local" else "GitHub-hosted"))

    def github_status(self):
        out = self.gh("api", "repos/%s/actions/runners" % self.repo, check=False)
        return [r for r in json.loads(out or "{}").get("runners", []) if r.get("name") == self.name]

    def online(self):
        return any(r.get("status") == "online" for r in self.github_status())

    def install(self):
        if self.installed():
            print("runner: already installed in " + os.path.relpath(self.dir, ROOT))
            return 0
        if self.gh("api", "repos/" + self.repo, "-q", ".private") != "true":
            raise SystemExit(
                "runner: %s is public. Anyone who opens a pull request could run code on this machine; not installing"
                % self.repo
            )
        osname = "win" if WINDOWS else ("osx" if MACOS else "linux")
        ext = "zip" if WINDOWS else "tar.gz"
        asset = "actions-runner-%s-%s-%s.%s" % (osname, ARCH, RUNNER_VERSION, ext)
        url = "https://github.com/actions/runner/releases/download/v%s/%s" % (RUNNER_VERSION, asset)
        os.makedirs(self.dir, exist_ok=True)
        archive = os.path.join(STATE, asset)
        print("runner: downloading %s from github.com/actions/runner" % asset)
        urllib.request.urlretrieve(url, archive)
        body = self.gh("api", "repos/actions/runner/releases/tags/v" + RUNNER_VERSION, "-q", ".body")
        tag = "%s-%s" % (osname, ARCH)
        want = re.search(r"<!-- BEGIN SHA %s -->([0-9a-f]{64})<!-- END SHA %s -->" % (tag, tag), body)
        with open(archive, "rb") as fh:
            got = hashlib.sha256(fh.read()).hexdigest()
        if not want or want.group(1) != got:
            os.remove(archive)
            raise SystemExit(
                "runner: checksum mismatch (want %s, got %s); not installing" % (want and want.group(1), got)
            )
        print("runner: sha256 verified (%s)" % got)
        if WINDOWS:
            with zipfile.ZipFile(archive) as z:
                z.extractall(self.dir, members=inside(self.dir, z.namelist()))
        else:
            with tarfile.open(archive) as t:
                members = [m for m in t.getmembers() if m.name in set(inside(self.dir, t.getnames()))]
                if hasattr(tarfile, "data_filter"):
                    t.extractall(self.dir, members=members, filter="data")
                else:
                    t.extractall(self.dir, members=members)
        os.remove(archive)
        token = self.gh("api", "-X", "POST", "repos/%s/actions/runners/registration-token" % self.repo, "-q", ".token")
        rc = subprocess.call(
            [
                self.script("config"),
                "--unattended",
                "--replace",
                "--url",
                "https://github.com/" + self.repo,
                "--token",
                token,
                "--name",
                self.name,
                "--labels",
                LABEL,
                "--work",
                "_work",
            ],
            cwd=self.dir,
        )
        if rc != 0:
            raise SystemExit("runner: config failed")
        print("runner: installed as %s. Run 'local-ci runner start' to route CI here." % self.name)
        return 0

    def write_env(self):
        """Runner environment: disk-guard hook, a writable tool cache (setup-*
        actions otherwise aim at the hosted-image paths), and PATH without Anaconda."""
        env_file = os.path.join(self.dir, ".env")
        keep = []
        if os.path.exists(env_file):
            with open(env_file, encoding="utf-8") as fh:
                keep = [
                    line.rstrip("\n")
                    for line in fh
                    if not re.match(
                        r"(ACTIONS_RUNNER_HOOK_JOB_STARTED|RUNNER_TOOL_CACHE|AGENT_TOOLSDIRECTORY|DOTNET_INSTALL_DIR|LANG)=",
                        line,
                    )
                ]
        hook = os.path.join(HOME, "runner", "job-started.ps1" if WINDOWS else "job-started.sh")
        os.makedirs(TOOL_CACHE, exist_ok=True)
        keep += [
            "ACTIONS_RUNNER_HOOK_JOB_STARTED=" + hook,
            "RUNNER_TOOL_CACHE=" + TOOL_CACHE,
            "AGENT_TOOLSDIRECTORY=" + TOOL_CACHE,
            "DOTNET_INSTALL_DIR=" + os.path.join(TOOL_CACHE, "dotnet"),
        ]
        if not WINDOWS:
            keep.append("LANG=en_US.UTF-8")
        with open(env_file, "w", encoding="utf-8") as fh:
            fh.write("\n".join(keep) + "\n")
        path_file = os.path.join(self.dir, ".path")
        if os.path.exists(path_file):
            with open(path_file, encoding="utf-8") as fh:
                parts = fh.read().strip().split(os.pathsep)
            with open(path_file, "w", encoding="utf-8") as fh:
                fh.write(os.pathsep.join(p for p in parts if not conda(p)) + "\n")

    def pid(self):
        try:
            with open(self.pidfile, encoding="utf-8") as fh:
                pid = int(fh.read().strip())
        except (OSError, ValueError):
            return None
        if WINDOWS:
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid], stdout=subprocess.PIPE, text=True).stdout
            return pid if str(pid) in out else None
        try:
            os.kill(pid, 0)
            return pid
        except OSError:
            return None

    def start(self):
        if not self.installed():
            raise SystemExit("runner: not installed (local-ci runner install)")
        self.write_env()
        if not self.pid():
            log = open(
                (
                    os.path.join(self.dir, "_diag", "local-ci-run.log")
                    if os.path.isdir(os.path.join(self.dir, "_diag"))
                    else os.path.join(self.dir, "local-ci-run.log")
                ),
                "a",
            )
            kw = (
                {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
                if WINDOWS
                else {"start_new_session": True}
            )
            p = subprocess.Popen(
                [self.script("run")], cwd=self.dir, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw
            )
            with open(self.pidfile, "w", encoding="utf-8") as fh:
                fh.write(str(p.pid))
            print("runner: started (pid %d)" % p.pid)
        for _ in range(24):
            if self.online():
                break
            time.sleep(5)
        if not self.online():
            raise SystemExit("runner: started but GitHub doesn't see it online; routing left unchanged")
        self.set_route("local")
        return 0

    def stop(self):
        self.set_route("hosted")
        pid = self.pid()
        if pid:
            if WINDOWS:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], stdout=subprocess.DEVNULL)
            else:
                # SIGTERM the whole tree (run.sh -> run-helper.sh -> Runner.Listener; the
                # listener ignores SIGINT from outside a terminal) so nothing is left behind.
                for child in [pid] + descendants(pid):
                    try:
                        os.kill(child, signal.SIGTERM)
                    except OSError:
                        pass
            print("runner: stopped (pid %d)" % pid)
        if os.path.exists(self.pidfile):
            os.remove(self.pidfile)
        return 0

    def status(self):
        if self.installed():
            pid = self.pid()
            print(
                "runner:      installed in %s (%s)"
                % (os.path.relpath(self.dir, ROOT), "running, pid %d" % pid if pid else "not running")
            )
        else:
            print("runner:      not installed")
        for r in self.github_status():
            print(
                "github:      %s %s%s [%s]"
                % (
                    r["name"],
                    r["status"],
                    " (busy)" if r.get("busy") else "",
                    ",".join(lbl["name"] for lbl in r.get("labels", [])),
                )
            )
        route = self.route()
        print("routing:     %s=%s" % (VAR, route))
        if route == "local" and not self.online():
            print("WARNING:     CI is routed here but this runner is offline: jobs will queue.")
            print("             Start it (local-ci runner start) or route back (local-ci runner stop).")
            return 1
        return 0

    def uninstall(self):
        self.stop()
        if not self.installed():
            print("runner: not installed")
            return 0
        token = self.gh("api", "-X", "POST", "repos/%s/actions/runners/remove-token" % self.repo, "-q", ".token")
        if subprocess.call([self.script("config"), "remove", "--token", token], cwd=self.dir) != 0:
            raise SystemExit("runner: config remove failed")
        rmtree(self.dir)
        print("runner: removed")
        return 0


def cmd_runner(args):
    sub = args[0] if args else "status"
    r = Runner()
    if sub not in ("install", "start", "stop", "status", "uninstall"):
        print("usage: local-ci runner install|start|stop|status|uninstall", file=sys.stderr)
        return 2
    return getattr(r, sub)()


COMMANDS = {
    "gate": cmd_gate,
    "sweep": cmd_sweep,
    "projects": cmd_projects,
    "report": cmd_report,
    "hook": cmd_hook,
    "pre-push": cmd_pre_push,
    "doctor": cmd_doctor,
    "runner": cmd_runner,
}


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "help"
    if cmd not in COMMANDS:
        print(__doc__.strip().split("\n\n")[1])
        return 0 if cmd in ("help", "-h", "--help") else 2
    try:
        return COMMANDS[cmd](argv[2:])
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv))
