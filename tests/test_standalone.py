"""local-ci as someone else would use it: its own clone, run against throwaway repositories."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HOME = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
OK = "#!/usr/bin/env bash\nexit 0\n"
BAD = "#!/usr/bin/env bash\necho broken on purpose\nexit 1\n"


def bash_works():
    try:
        return subprocess.run(["bash", "-c", "exit 0"]).returncode == 0
    except OSError:
        return False


@unittest.skipUnless(bash_works(), "needs bash")
class Standalone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.tool = os.path.join(cls.tmp, "tool with space", "local-ci")
        shutil.copytree(
            HOME, cls.tool, ignore=shutil.ignore_patterns("runs", ".ci", ".git", ".local-ci", "__pycache__")
        )
        cls.run_git(cls.tool, "init", "-q", "--template=")

    @staticmethod
    def run_git(cwd, *args, check=True):
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args]
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(LOCAL_CI_MIN_FREE_GB="0", PYTHON=sys.executable)
        p = subprocess.run(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if check and p.returncode != 0:
            raise AssertionError("git %s\n%s" % (args, p.stdout))
        return p if not check else p.stdout.strip()

    def setUp(self):
        self.repo = tempfile.mkdtemp(dir=self.tmp)
        self.git("init", "-q", "--template=", "-b", "main")

    def git(self, *args, check=True):
        return self.run_git(self.repo, *args, check=check)

    def write(self, path, text):
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def commit(self, **files):
        for path, text in files.items():
            self.write(path, text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def ci(self, *args, tool=None, cwd=None, **env):
        full = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "LOCAL_CI_"))}
        full.update(
            LOCAL_CI_MIN_FREE_GB="0",
            PYTHONDONTWRITEBYTECODE="1",
            GIT_CEILING_DIRECTORIES=os.path.dirname(os.path.realpath(self.tmp)),
            **env,
        )
        cmd = [sys.executable, os.path.join(tool or self.tool, "local_ci.py"), *args]
        p = subprocess.run(
            cmd, cwd=cwd or self.repo, env=full, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        return p.returncode, p.stdout

    def with_remote(self):
        bare = tempfile.mkdtemp(dir=self.tmp)
        self.run_git(bare, "init", "-q", "--bare", "--template=", "-b", "main")
        self.git("remote", "add", "origin", bare)
        return bare

    def test_one_project_repo(self):
        base = self.commit(**{"ci/run.sh": OK})
        self.assertEqual(self.ci("projects"), (0, ".\n"))
        rc, out = self.ci("sweep", "--all")
        self.assertEqual(rc, 0, out)
        self.commit(**{"ci/run.sh": BAD})
        rc, out = self.ci("gate", base)
        self.assertEqual(rc, 1, out)
        self.assertIn("ci/run.sh --fast", self.ci("report")[1])
        with open(self.log("root"), encoding="utf-8") as fh:
            self.assertIn("broken on purpose", fh.read())

    def log(self, name):
        runs = os.path.join(self.repo, ".local-ci", "runs")
        with open(os.path.join(runs, "latest.txt"), encoding="utf-8") as fh:
            return os.path.join(runs, fh.read().strip(), name + ".log")

    def test_monorepo_checks_only_what_changed_from_the_commit(self):
        sees = "#!/usr/bin/env bash\ncat ../../common/x.txt && [ ! -e ../a ]\n"
        config = json.dumps({"projects": ["apps/*"], "shared": ["common"]})
        base = self.commit(
            **{"local-ci.json": config, "common/x.txt": "1", "apps/a/ci/run.sh": OK, "apps/b/ci/run.sh": sees}
        )
        self.commit(**{"apps/b/new.txt": "1"})
        self.write("apps/b/ci/run.sh", BAD)  # uncommitted: must not matter
        rc, out = self.ci("gate", base)
        self.assertEqual(rc, 0, out)
        self.assertIn("pass apps/b", out)
        self.assertNotIn("apps/a", out)
        self.git("checkout", "-q", ".")
        base = self.git("rev-parse", "HEAD")
        self.commit(**{"common/x.txt": "2"})
        rc, out = self.ci("gate", base)
        self.assertEqual(rc, 0, out)
        self.assertIn("2 passed", out)

    def test_leaves_nothing_behind(self):
        self.commit(**{"a/ci/run.sh": OK, "b/ci/run.sh": BAD})
        self.assertEqual(self.ci("sweep", "--all")[0], 1)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        self.assertEqual(os.listdir(os.path.join(self.repo, ".local-ci", "work")), [])

    def test_the_hook_guards_real_pushes(self):
        bare = self.with_remote()
        self.commit(**{"ci/run.sh": OK})
        rc, out = self.ci("hook", "install")
        self.assertEqual(rc, 0, out)
        first = self.git("push", "origin", "main")
        self.assertIn("1 passed", first)  # nothing to compare with yet: everything is checked
        good = self.git("rev-parse", "HEAD")

        self.commit(**{"ci/run.sh": BAD})
        refused = self.git("push", "origin", "main", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("push refused", refused.stdout)
        self.assertEqual(self.run_git(bare, "rev-parse", "main"), good)

        self.commit(**{"ci/run.sh": OK, "x.txt": "1"})
        self.git("push", "origin", "main")
        self.assertEqual(self.run_git(bare, "rev-parse", "main"), self.git("rev-parse", "HEAD"))

        self.commit(**{"README.md": "words"})
        self.assertIn("no project checks needed", self.git("push", "origin", "main"))
        self.git("push", "origin", "HEAD:side")
        self.assertNotIn("[local-ci]", self.git("push", "origin", ":side"))
        self.assertEqual(self.ci("hook", "remove")[0], 0)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "hooks", "pre-push")))

    def test_the_hook_never_replaces_someone_elses(self):
        self.write(".git/hooks/pre-push", "#!/bin/sh\necho mine\n")
        for action in ("install", "remove"):
            rc, out = self.ci("hook", action)
            self.assertEqual(rc, 1, out)
        with open(os.path.join(self.repo, ".git/hooks/pre-push"), encoding="utf-8") as fh:
            self.assertIn("echo mine", fh.read())
        self.git("config", "core.hooksPath", ".husky")
        self.assertIn("core.hooksPath", self.ci("hook", "install")[1])

    def test_a_copy_inside_a_repo_checks_that_repo_from_anywhere(self):
        shutil.copytree(self.tool, os.path.join(self.repo, "tools", "local-ci"), ignore=shutil.ignore_patterns(".git"))
        self.commit(**{"a/ci/run.sh": OK})
        tool = os.path.join(self.repo, "tools", "local-ci")
        self.assertEqual(self.ci("projects", tool=tool, cwd=self.tmp), (0, "a\ntools\n"))

    def test_clear_errors(self):
        rc, out = self.ci("projects", cwd=self.tmp)
        self.assertEqual((rc, "inside a git repository" in out), (1, True), out)
        self.commit(**{"local-ci.json": '{"project": []}', "a/x.py": ""})
        rc, out = self.ci("sweep", "--all")
        self.assertEqual((rc, "unknown setting project" in out), (1, True), out)

    def test_doctor_needs_no_github(self):
        self.commit(**{"a/x.py": ""})
        rc, out = self.ci("doctor")
        self.assertEqual((rc, "not installed (optional)" in out), (0, True), out)


if __name__ == "__main__":
    unittest.main()
