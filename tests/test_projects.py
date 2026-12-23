import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import projects  # noqa: E402


class Repo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.git("init", "-q", "--template=")

    def git(self, *args):
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args]
        return subprocess.run(cmd, cwd=self.root, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()

    def commit(self, **files):
        for path, text in files.items():
            self.write(path, text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def add(self, *paths):
        return self.commit(**{p: str(os.urandom(4)) for p in paths})

    def write(self, path, text):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)

    def finder(self, **config):
        self.write(projects.CONFIG, json.dumps(config))
        return projects.ProjectFinder(self.root, projects.load_config(self.root))


class FindTests(Repo):
    def test_a_root_build_file_makes_the_whole_repo_one_project(self):
        self.add("package.json", "src/a.js")
        self.assertEqual(self.finder().all_projects(), ["."])

    def test_otherwise_each_top_level_folder_is_a_project(self):
        self.add("api/a.py", "web/b.js", "docs/c.py", "scripts/d.py", "_old/e.py", ".github/f.yml", "README.md")
        self.assertEqual(self.finder().all_projects(), ["api", "web"])

    def test_patterns_match_whole_segments_and_ignore_wins(self):
        self.add("apps/web/src/a.js", "apps/old/a.js", "apps/.cache/a", "libs/x/a.js", "package.json")
        f = self.finder(projects=["apps/*", "libs/*"], ignore=["apps/old"])
        self.assertEqual(f.all_projects(), ["apps/web", "libs/x"])

    def test_names_with_spaces_and_accents(self):
        self.add("my app/a.py", "café/b.py")
        self.assertEqual(self.finder().all_projects(), ["café", "my app"])


class ChangedTests(Repo):
    def test_only_touched_projects_and_not_for_docs(self):
        base = self.add("a/x.py", "b/x.py")
        head = self.add("b/x.py", "a/README.md", "a/LICENSE", "top.txt")
        self.assertEqual(self.finder().changed(base, head), {"b"})

    def test_a_file_moved_between_projects_counts_for_both(self):
        base = self.commit(**{"a/x.py": "same text\n" * 20, "a/keep.py": "1", "b/keep.py": "1"})
        self.git("mv", "a/x.py", "b/x.py")
        self.assertEqual(self.finder().changed(base, self.commit()), {"a", "b"})

    def test_a_shared_path_touches_everything(self):
        base = self.add("a/x.py", "b/x.py", "common/c.py", "lock.json", "commonly/x.py")
        f = self.finder(shared=["common", "lock.json"], ignore=["common", "commonly"])
        self.assertEqual(f.changed(base, self.add("commonly/x.py")), set())
        self.assertEqual(f.changed(self.git("rev-parse", "HEAD"), self.add("common/c.py")), {"a", "b"})
        self.assertEqual(f.changed(self.git("rev-parse", "HEAD"), self.add("lock.json")), {"a", "b"})

    def test_the_deepest_project_owns_a_file(self):
        f = self.finder(projects=[".", "apps", "apps/*"])
        base = self.add("apps/web/x.js", "root.py")
        self.assertEqual(f.changed(base, self.add("apps/web/x.js")), {"apps/web"})
        self.assertEqual(f.changed(self.git("rev-parse", "HEAD"), self.add("root.py")), {"."})

    def test_without_a_base_everything_is_checked(self):
        head = self.add("a/x.py", "b/x.py")
        for base in ("", None, "0" * 40, "origin/nope"):
            self.assertEqual(self.finder().changed(base, head), {"a", "b"})


class ConfigTests(Repo):
    def test_defaults_without_a_file(self):
        self.assertEqual(projects.load_config(self.root)["runner"], projects.RUNNER_DEFAULTS)

    def test_mistakes_are_errors(self):
        for text in (
            "{nope",
            "[]",
            '{"project": ["a"]}',
            '{"projects": "a"}',
            '{"projects": []}',
            '{"projects": ["/"]}',
            '{"base": 3}',
            '{"runner": {"labels": "x"}}',
            '{"runner": {"label": "a b"}}',
        ):
            self.write(projects.CONFIG, text)
            with self.subTest(text), self.assertRaises(projects.ConfigError):
                projects.load_config(self.root)


if __name__ == "__main__":
    unittest.main()
