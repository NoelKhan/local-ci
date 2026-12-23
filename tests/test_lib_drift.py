import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import local_ci  # noqa: E402

TEMPLATE = os.path.join(HERE, "..", "templates", "ci-lib.sh")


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
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def write(self, rel, data):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def test_reports_only_differing_tracked_copies(self):
        with open(TEMPLATE, "rb") as f:
            good = f.read()
        self.write("local-ci/templates/ci-lib.sh", good)
        self.write("a/ci/lib.sh", good)
        self.write("b/ci/lib.sh", good + b"# edited\n")
        self.write("c/ci/lib.sh.bak", b"not a lib")
        git(self.root, "init", "-q", "--template=")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "x")
        self.assertEqual(local_ci.lib_drift(self.root), ["b/ci/lib.sh"])

    def test_ignores_a_project_lib_that_is_not_a_template_copy(self):
        with open(TEMPLATE, "rb") as f:
            good = f.read()
        self.write("local-ci/templates/ci-lib.sh", good)
        self.write("own/ci/lib.sh", b"#!/usr/bin/env bash\n# Helpers of my own.\n")
        self.write("b/ci/lib.sh", good.replace(b"ci_finish", b"ci_done"))
        git(self.root, "init", "-q", "--template=")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "x")
        self.assertEqual(local_ci.lib_drift(self.root), ["b/ci/lib.sh"])

    def test_no_template_means_no_drift(self):
        self.write("a/ci/lib.sh", b"x")
        git(self.root, "init", "-q", "--template=")
        git(self.root, "add", "-A")
        self.assertEqual(local_ci.lib_drift(self.root), [])


if __name__ == "__main__":
    unittest.main()
