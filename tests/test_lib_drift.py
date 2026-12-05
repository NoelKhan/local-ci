import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import local_ci  # noqa: E402

REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
SCRATCH = os.path.join(REPO, ".local-ci", "scratch", "local-first-ci", "drift")


def git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class LibDriftTests(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(SCRATCH, ignore_errors=True)
        os.makedirs(os.path.join(SCRATCH, "local-ci", "templates"))
        self.template = os.path.join(REPO, "local-ci", "templates", "ci-lib.sh")

    def write(self, rel, data):
        path = os.path.join(SCRATCH, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def test_reports_only_differing_tracked_copies(self):
        with open(self.template, "rb") as f:
            good = f.read()
        self.write("local-ci/templates/ci-lib.sh", good)
        self.write("a/ci/lib.sh", good)
        self.write("b/ci/lib.sh", good + b"# edited\n")
        self.write("c/ci/lib.sh.bak", b"not a lib")
        git(SCRATCH, "init", "-q", "--template=")
        git(SCRATCH, "add", "-A")
        git(SCRATCH, "commit", "-q", "-m", "x")
        self.assertEqual(local_ci.lib_drift(SCRATCH), ["b/ci/lib.sh"])

    def test_ignores_a_project_lib_that_is_not_a_template_copy(self):
        with open(self.template, "rb") as f:
            good = f.read()
        self.write("local-ci/templates/ci-lib.sh", good)
        self.write("own/ci/lib.sh", b"#!/usr/bin/env bash\n# Helpers of my own.\n")
        self.write("b/ci/lib.sh", good.replace(b"ci_finish", b"ci_done"))
        git(SCRATCH, "init", "-q", "--template=")
        git(SCRATCH, "add", "-A")
        git(SCRATCH, "commit", "-q", "-m", "x")
        self.assertEqual(local_ci.lib_drift(SCRATCH), ["b/ci/lib.sh"])

    def test_no_template_means_no_drift(self):
        self.write("a/ci/lib.sh", b"x")
        git(SCRATCH, "init", "-q", "--template=")
        git(SCRATCH, "add", "-A")
        self.assertEqual(local_ci.lib_drift(SCRATCH), [])


if __name__ == "__main__":
    unittest.main()
