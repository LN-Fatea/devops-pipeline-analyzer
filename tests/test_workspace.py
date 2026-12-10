"""Disposable Git integration tests. Use an isolated local temporary directory."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from devops_analyzer.cli import main
from devops_analyzer.git import identity


def git(path, *args):
    return subprocess.check_output(
        ["git", "-C", str(path), "-c", "user.name=Example",
         "-c", "user.email=example@example.invalid", *args], stderr=subprocess.PIPE
    ).decode().strip()


def repository(path):
    path.mkdir(parents=True)
    git(path, "init", "-b", "main")
    (path / "pom.xml").write_bytes(b"<project/>")
    git(path, "add", "pom.xml")
    git(path, "commit", "-m", "Initial tree")
    return path


def snapshot(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes())
            for p in root.rglob("*") if p.is_file() and not p.is_symlink()}


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "repos"
        self.root.mkdir()
        self.file = self.base / "workspace.yaml"
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file")
        isolated = patch.dict(os.environ, env, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.call("init", "--root", str(self.root))

    def call(self, *args, code=0):
        stream = io.StringIO()
        with redirect_stdout(stream):
            result = main([*args, "--config", str(self.file)])
        self.assertEqual(result, code, stream.getvalue())
        return json.loads(stream.getvalue())

    def configure(self, **options):
        data = yaml.safe_load(self.file.read_text(encoding="utf-8"))
        data["discovery"].update(options)
        self.file.write_text(yaml.safe_dump(data), encoding="utf-8")

    def test_configuration(self):
        before = self.file.read_bytes()
        self.call("init", "--root", str(self.root), code=4)
        self.assertEqual(before, self.file.read_bytes())
        self.call("doctor")
        self.assertEqual(self.call("discover")["coverage"]["checkouts"], 0)
        self.file = self.root / "inside.yaml"
        self.call("init", "--root", str(self.root), code=4)
        self.assertFalse(self.file.exists())
        self.file = self.base / "bad.yaml"
        for text in ("workspace: [", "workspace: {}\nworkspace: {}",
                     "workspace: {root: repos}\ngit: {fetch: true}"):
            self.file.write_text(text, encoding="utf-8")
            self.call("discover", code=2)

    def test_identity(self):
        self.assertEqual(identity("git@github.com:org/project.git"), "github.com/org/project")
        self.assertEqual(identity("https://user:canary@github.com/org/project.git?token=secret"),
                         "github.com/org/project")
        self.assertEqual(identity("git@ssh.dev.azure.com:v3/org/team/app"),
                         identity("https://dev.azure.com/org/team/_git/app"))

    def test_nested_duplicates_and_integrity(self):
        parent = repository(self.root / "team" / "app")
        git(parent, "remote", "add", "origin", "https://x:canary@github.com/demo/app.git")
        git(parent, "tag", "v1")
        repository(parent / "tools" / "child")
        repository(self.root / "other" / "app")
        (parent / "module").mkdir()
        (parent / "module" / "package.json").write_bytes(b"{}")
        (parent / "pom.xml").write_bytes(b"staged")
        git(parent, "add", "pom.xml")
        (parent / "pom.xml").write_bytes(b"changed again")
        git(parent, "config", "core.fsmonitor", "touch SENTINEL")
        git(parent, "config", "filter.example.clean", "touch SENTINEL")
        (parent / ".gitattributes").write_text("pom.xml filter=example\n")
        before = snapshot(self.root)
        data = self.call("inventory", code=3)
        self.assertEqual(before, snapshot(self.root))
        self.assertNotIn("canary", json.dumps(data))
        result = data["results"]
        rows = {row["path"]: row for row in result["repositories"]}
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows["team/app/tools/child"]["parent"], "team/app")
        self.assertEqual(len(result["duplicate_names"]["app"]), 2)
        app = rows["team/app"]
        self.assertTrue(app["monorepo_candidate"])
        self.assertIn("refs/tags/v1", app["refs"])
        self.assertEqual(app["working_state"]["different"], 1)
        self.assertEqual(app["working_state"]["staged_paths_vs_head"], 1)

    def test_directory_blocks(self):
        for name in ("vendor/a", "team/archive/b", "retired/c", "active"):
            repository(self.root / name)
        (self.root / ".gitignore").write_text("vendor/\n")
        self.assertEqual(self.call("discover")["coverage"]["checkouts"], 4)
        self.configure(exclude_directories=["vendor"], exclude_paths=["retired"],
                       exclude_patterns=["**/archive/**"], exclude_repositories=["active"])
        self.assertEqual(self.call("discover")["coverage"], {
            "checkouts": 0, "excluded": 4, "diagnostics": 0})
        self.configure(exclude_paths=["../outside"])
        self.call("discover", code=2)

    def test_worktrees_and_submodules(self):
        parent = repository(self.root / "parent")
        lib = repository(self.root / "library")
        git(parent, "worktree", "add", "-b", "feature", str(self.root / "linked"))
        git(parent, "-c", "protocol.file.allow=always", "submodule", "add", str(lib), "embedded")
        oid = git(lib, "rev-parse", "HEAD")
        git(parent, "update-index", "--add", "--cacheinfo", f"160000,{oid},missing")
        result = self.call("discover", code=3)["results"]
        rows = {r["path"]: r for r in result["repositories"]}
        self.assertEqual(rows["linked"]["storage"], rows["parent"]["storage"])
        self.assertEqual(rows["linked"]["kind"], "worktree")
        self.assertEqual(rows["parent/embedded"]["expected_commit"], oid)
        self.assertEqual(result["unavailable_submodules"],
                         [{"path": "parent/missing", "expected_commit": oid}])

    def test_outside_storage(self):
        outside = repository(self.base / "outside")
        git(outside, "worktree", "add", "-b", "second", str(self.root / "linked"))
        result = self.call("discover", code=3)
        self.assertEqual(result["diagnostics"][0]["code"], "external_git_storage")

    def test_link_cycle(self):
        try:
            (self.root / "loop").symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest("Creating directory links is unavailable")
        self.assertEqual(self.call("discover", code=3)["diagnostics"][0]["code"], "link_skipped")
