"""Which folders of a repository are projects, and which of them a change touches.

Used for any repository that doesn't bring its own scripts/ci/changed_projects.py. Settings
come from an optional local-ci.json at the repository root:

    {
      "projects": ["apps/*", "libs/*"],
      "ignore": ["apps/legacy"],
      "shared": ["package.json", "libs/common"],
      "base": "origin/main",
      "runner": {"label": "local-ci", "variable": "LOCAL_CI_RUNNER"}
    }

Without "projects", a repository with a build file at its root is one project, and any other
is one project per top-level folder.
"""

import fnmatch
import json
import os
import re
import subprocess

CONFIG = "local-ci.json"
DEFAULTS = {"projects": None, "ignore": [], "shared": [], "base": None, "runner": {}}
RUNNER_DEFAULTS = {"label": "local-ci", "variable": "LOCAL_CI_RUNNER"}
NOT_PROJECTS = ("docs", "scripts", "logs")
ROOT_BUILD_FILES = {
    "ci/run.sh",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "go.mod",
    "Cargo.toml",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
}
DOCS = re.compile(r"\.mdx?$|(^|/)LICENSE$")


class ConfigError(Exception):
    pass


def load_config(root):
    """local-ci.json over the defaults; a typo is an error, not a silently ignored setting."""
    path = os.path.join(root, CONFIG)
    given = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                given = json.load(fh)
        except ValueError as e:
            raise ConfigError("%s is not valid JSON: %s" % (CONFIG, e))
    if not isinstance(given, dict):
        raise ConfigError("%s must hold an object" % CONFIG)
    check_keys(given, DEFAULTS, "")
    for key in ("projects", "ignore", "shared"):
        value = given.get(key)
        if value is None:
            continue
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip("/") for v in value):
            raise ConfigError('%s: "%s" must be a list of paths' % (CONFIG, key))
        given[key] = [v.strip("/") for v in value]
    if given.get("projects") == []:
        raise ConfigError('%s: "projects" is empty, so nothing would be checked' % CONFIG)
    if not isinstance(given.get("base") or "", str):
        raise ConfigError('%s: "base" must be a branch name such as origin/main' % CONFIG)
    runner = given.get("runner") or {}
    if not isinstance(runner, dict):
        raise ConfigError('%s: "runner" must be an object' % CONFIG)
    check_keys(runner, RUNNER_DEFAULTS, "runner.")
    if not all(isinstance(v, str) and re.match(r"^[\w-]+$", v) for v in runner.values()):
        raise ConfigError("%s: runner settings may only use letters, digits, - and _" % CONFIG)
    return dict(DEFAULTS, **dict(given, runner=dict(RUNNER_DEFAULTS, **runner)))


def check_keys(given, known, prefix):
    unknown = sorted(set(given) - set(known))
    if unknown:
        raise ConfigError(
            "%s: unknown setting %s (known: %s)"
            % (CONFIG, ", ".join(prefix + k for k in unknown), ", ".join(sorted(known)))
        )


def within(path, folder):
    return folder == "." or path == folder or path.startswith(folder + "/")


def matches(folder, pattern):
    """Glob match, one path segment at a time, so apps/* is not apps/web/src."""
    a, b = folder.split("/"), pattern.split("/")
    if len(a) != len(b):
        return False
    return all(fnmatch.fnmatchcase(x, y) and (not x.startswith(".") or y.startswith(".")) for x, y in zip(a, b))


class ProjectFinder:
    """The same three calls as Self-made's changed_projects module: all_projects, changed, select."""

    def __init__(self, root, config):
        self.root = root
        self.config = config
        self.head = "HEAD"

    def git(self, *args):
        p = subprocess.run(["git", *args], cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if p.returncode != 0:
            raise RuntimeError("git %s: %s" % (args[0], p.stderr.decode("utf-8", "replace").strip()))
        return [f for f in p.stdout.decode("utf-8", "replace").split("\0") if f]

    def patterns(self, files):
        if self.config["projects"]:
            return self.config["projects"]
        return ["."] if ROOT_BUILD_FILES.intersection(files) else ["*"]

    def all_projects(self):
        files = self.git("ls-tree", "-r", "-z", "--name-only", self.head)
        folders = set()
        for f in files:
            parts = f.split("/")[:-1]
            folders.update("/".join(parts[: i + 1]) for i in range(len(parts)))
        found = set()
        for pattern in self.patterns(files):
            if pattern == ".":
                found.add(".")
            found.update(f for f in folders if matches(f, pattern))
        if not self.config["projects"]:
            found = {f for f in found if f not in NOT_PROJECTS and not f.startswith("_")}
        return sorted(f for f in found if not any(matches(f, i) for i in self.config["ignore"]))

    def changed(self, base, head="HEAD"):
        """Projects touched between two commits. Everything, if there is no base to compare with."""
        self.head = head
        projects = self.all_projects()
        try:
            self.git("rev-parse", "--verify", "--quiet", (base or "") + "^{commit}")
        except RuntimeError:
            return set(projects)
        names = set()
        for path in self.git("diff", "-z", "--name-only", "--no-renames", base, head):
            if any(within(path, s) for s in self.config["shared"]):
                return set(projects)
            owners = [p for p in projects if within(path, p)]
            if owners and not DOCS.search(path):
                names.add(max(owners, key=lambda p: (p != ".", len(p))))
        return names

    def select(self, candidates, local=True):
        return sorted(set(candidates) & set(self.all_projects()))
