import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import local_ci  # noqa: E402


class ToolsBinTests(unittest.TestCase):
    def test_tools_bin_lives_in_the_main_checkout(self):
        # Every worktree shares the main checkout's .local-ci/tools/bin.
        main = os.path.dirname(os.path.abspath(local_ci.git_common_dir()))
        self.assertEqual(local_ci.TOOLS_BIN, os.path.join(main, ".local-ci", "tools", "bin"))

    def test_check_env_puts_tools_bin_first_when_it_exists(self):
        with mock.patch.object(local_ci, "TOOLS_BIN", HERE), mock.patch.dict(os.environ, {"PATH": "/usr/bin"}):
            path = local_ci.check_env()["PATH"].split(os.pathsep)
        self.assertEqual(path[0], HERE)
        self.assertIn("/usr/bin", path)

    def test_check_env_skips_a_missing_tools_bin(self):
        missing = os.path.join(HERE, "no-such-dir")
        with mock.patch.object(local_ci, "TOOLS_BIN", missing), mock.patch.dict(os.environ, {"PATH": "/usr/bin"}):
            path = local_ci.check_env()["PATH"].split(os.pathsep)
        self.assertNotIn(missing, path)


if __name__ == "__main__":
    unittest.main()
