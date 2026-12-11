"""Local-only engineering scenarios using synthetic repositories."""
import json
import unittest
import test_workspace as fixtures
from test_workspace import git, repository, snapshot


class EngineeringTests(unittest.TestCase):
    setUp = fixtures.WorkspaceTests.setUp
    call = fixtures.WorkspaceTests.call
    configure = fixtures.WorkspaceTests.configure

    def prepare(self):
        lib = repository(self.root / "lib")
        app = repository(self.root / "app")
        template = lib / "build.yml"
        template.write_bytes(b"parameters:\n- name: target\n  default: dev\n"
                             b"- name: oldOption\n  default: true\nsteps: []\n")
        git(lib, "add", "build.yml")
        git(lib, "commit", "-m", "Baseline")
        git(lib, "tag", "base")
        (app / "azure-pipelines.yml").write_text(
            "steps:\n- template: wrapper.yml\n", encoding="utf-8")
        (app / "wrapper.yml").write_text(
            "steps:\n- template: build.yml@lib\n  condition: succeeded()\n", encoding="utf-8")
        (app / "fixed.yml").write_text(
            "resources:\n  repositories:\n  - repository: fixed\n    name: lib\n"
            "    ref: refs/tags/base\nsteps:\n- template: build.yml@fixed\n", encoding="utf-8")
        return lib, template

    def test_impact_keeps_pins_separate(self):
        lib, template = self.prepare()
        template.write_bytes(b"parameters:\n- name: target\n  default: prod\nsteps: []\n")
        git(lib, "add", "build.yml")
        template.write_bytes(b"parameters: []\nsteps: []\n")
        before = snapshot(self.root)
        view = self.call("impact", "--repo", "lib", "--staged")["results"]
        row = next(r for r in view["changes"] if r["file"] == "lib/build.yml")
        self.assertEqual({v["change"] for v in row["contract_changes"]}, {"removed", "default_changed"})
        current = [c for c in row["consumers"] if c["classification"] == "potential_impact"]
        self.assertTrue(any(c["distance"] == 2 and c["conditional_file"] for c in current))
        self.assertFalse(any(c["consumer"] == "app/fixed.yml" for c in current))
        self.assertTrue(any(c["classification"] == "pinned_tag" for c in row["consumers"]))
        live = self.call("impact", "--repo", "lib", "--working-tree")["results"]
        change = next(c for c in live["changes"] if c["file"] == "lib/build.yml")
        self.assertTrue(all(f["change"] == "removed" for f in change["contract_changes"]))
        self.assertEqual(before, snapshot(self.root))

    def test_refs_deletion_and_migration(self):
        lib, template = self.prepare()
        git(lib, "rm", "build.yml")
        (lib / "Dockerfile").write_bytes(b"FROM python:3.13\n")
        git(lib, "add", "Dockerfile")
        git(lib, "commit", "-m", "Replace template")
        head = git(lib, "rev-parse", "HEAD")
        view = self.call("compare", "lib", "--from", "base", "--to", head, code=3)["results"]
        self.assertEqual(view["after"], head)
        self.assertGreater(view["removed_edge_count"], 0)
        changes = {r["file"]: r for r in view["changes"]}
        self.assertEqual(changes["lib/build.yml"]["change"], "deleted")
        self.assertTrue(any(c["side"] == "before" for c in changes["lib/build.yml"]["consumers"]))
        self.assertEqual(changes["lib/Dockerfile"]["technology_changes"][0]["after"], ["3.13"])
        self.assertFalse(template.exists())
        self.call("compare", "lib", "--from", "missing", "--to", head, code=4)

    def test_snapshot_retention_and_policy(self):
        _, template = self.prepare()
        self.call("index")
        self.call("snapshot", "create", "--name", "original")
        self.call("snapshot", "create", "--name", "original", code=2)
        template.write_text("steps: []\n", encoding="utf-8")
        self.call("refresh")
        self.call("snapshot", "create", "--name", "changed")
        delta = self.call("snapshot", "compare", "original", "changed")["results"]
        self.assertEqual(delta["files"], [{"file": "lib/build.yml", "change": "modified"}])
        self.configure(exclude_repositories=["app"])
        self.call("refresh")
        self.call("snapshot", "compare", "original", "changed", code=4)

    def test_log_signals_do_not_reproduce_text(self):
        app = repository(self.root / "app")
        (app / "azure-pipelines.yml").write_text("steps:\n- bash: mvn package\n")
        self.call("index")
        log = self.base / "sample.log"
        log.write_text("##[error] command stopped\nmvn: permission denied canary-do-not-copy\n")
        result = self.call("diagnose", "app", "--log", str(log))
        first = result["results"]["first_specific_or_generic"]
        self.assertEqual(first["category"], "permission")
        self.assertEqual(first["log_line"], 2)
        self.assertEqual(first["possible_sources"][0]["file"], "app/azure-pipelines.yml")
        self.assertNotIn("canary-do-not-copy", json.dumps(result))
        self.assertNotIn(b"canary-do-not-copy", (self.base / ".devops-analyzer/analysis.sqlite3").read_bytes())
        log.write_text("no recognized error here\n")
        self.call("diagnose", "app", "--log", str(log), code=3)
        internal = app / "internal.log"
        internal.write_text("unavailable")
        self.call("diagnose", "app", "--log", str(internal), code=4)

    def test_invalid_modes(self):
        self.call("impact", "--repo", "app", code=2)
        self.call("impact", "--repo", "app", "--staged", "--working-tree", code=2)
        self.call("compare", "app", "--from", "main", code=2)
        self.call("snapshot", "compare", "one", code=2)
        self.call("diagnose", "app", code=2)
