import os
import unittest

HOME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
UPSTREAM = os.path.join(HOME, "..", "scripts", "ci")


def read(path):
    with open(path, "rb") as fh:
        return fh.read().replace(b"\r\n", b"\n")


class SharedCopies(unittest.TestCase):
    """Self-made uses its own scripts/ci; this folder carries copies for everyone else."""

    @unittest.skipUnless(os.path.exists(os.path.join(UPSTREAM, "check_project.py")), "only in the monorepo")
    def test_copies_match(self):
        for ours, theirs in (("check_project.py", "check_project.py"), ("bin/_python.sh", "_python.sh")):
            self.assertEqual(
                read(os.path.join(HOME, ours)),
                read(os.path.join(UPSTREAM, theirs)),
                "copy scripts/ci/%s over local-ci/%s" % (theirs, ours),
            )

    def test_ci_lib_is_the_template(self):
        self.assertEqual(read(os.path.join(HOME, "ci/lib.sh")), read(os.path.join(HOME, "templates/ci-lib.sh")))


if __name__ == "__main__":
    unittest.main()
