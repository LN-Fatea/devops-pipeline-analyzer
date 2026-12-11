"""Run in an isolated environment with a local Git executable."""
import json
from unittest.mock import patch
import unittest
import yaml

import test_workspace as fixtures
from test_workspace import git, repository
from devops_analyzer.pipelines import extract


class AnalysisTests(unittest.TestCase):
    setUp = fixtures.WorkspaceTests.setUp
    call = fixtures.WorkspaceTests.call
    configure = fixtures.WorkspaceTests.configure

    def test_refresh_and_policy(self):
        repo = repository(self.root / "project")
        path = repo / "azure-pipelines.yml"
        path.write_text("steps:\n- script: echo hello\n", encoding="utf-8")
        first = self.call("index")
        again = self.call("refresh")
        self.assertEqual(again["results"]["reused"], first["results"]["files"])
        self.assertNotEqual(first["generation"], again["generation"])
        path.write_text("steps:\n- script: mvn package\n", encoding="utf-8")
        self.assertGreater(self.call("refresh")["results"]["reused"], 0)
        self.assertIn("mvn", json.dumps(self.call("explain", "project")))
        with patch("devops_analyzer.knowledge.Builder.build", side_effect=OSError):
            self.call("refresh", code=4)
        self.assertIn("mvn", json.dumps(self.call("explain", "project")))
        path.unlink()
        self.call("refresh")
        self.assertEqual(self.call("search", "azure")["results"]["matches"], [])
        self.configure(exclude_repositories=["project"])
        self.call("search", "project", code=2)
        self.call("refresh")
        self.assertEqual(self.call("search", "project")["results"]["matches"], [])

    def test_revision_and_reverse_lookup(self):
        app = repository(self.root / "app")
        shared = repository(self.root / "templates")
        git(shared, "remote", "add", "origin", "https://dev.azure.com/example/team/_git/templates")
        entry = shared / "build.yml"
        entry.write_text("steps:\n- script: mvn package\n", encoding="utf-8")
        git(shared, "add", "build.yml")
        git(shared, "commit", "-m", "Shared build")
        git(shared, "tag", "v1")
        oid = git(shared, "rev-parse", "HEAD")
        entry.write_text("steps:\n- script: npm install\n", encoding="utf-8")
        (app / "azure-pipelines.yml").write_text(
            "resources:\n  repositories:\n  - repository: lib\n    name: team/templates\n"
            "    ref: refs/tags/v1\nsteps:\n- template: build.yml@lib\n", encoding="utf-8")
        self.call("index")
        view = self.call("explain", "app")["results"]
        pinned = "templates/build.yml@" + oid
        self.assertEqual(view["relationships"][0]["target"], pinned)
        self.assertIn("mvn", json.dumps(view))
        self.assertNotIn("npm", json.dumps(view))
        callers = self.call("consumers", pinned)["results"]["relationships"]
        self.assertEqual(callers[0]["source"], "app/azure-pipelines.yml")
        git(shared, "tag", "-d", "v1")
        self.call("refresh", code=3)
        self.assertIn("missing_revision", json.dumps(self.call("resolve", "app", code=3)))

    def test_cycle_and_exclusions(self):
        app = repository(self.root / "app")
        for here, there in [("azure-pipelines", "second"), ("second", "azure-pipelines")]:
            (app / (here + ".yml")).write_text(f"steps:\n- template: {there}.yml\n")
        self.call("index")
        self.assertIn("cycle", json.dumps(self.call("dependencies", "app/azure-pipelines.yml", code=3)))
        self.configure(exclude_paths=["app/second.yml"])
        self.call("refresh", code=3)
        view = self.call("dependencies", "app", code=3)
        self.assertEqual(view["results"]["relationships"][0]["status"], "excluded")

    def test_trace_redaction_and_environment(self):
        app = repository(self.root / "api")
        (app / "pipeline.yml").write_text(
            "on: push\njobs:\n  deploy:\n    environment: PROD\n    env:\n"
            "      TARGET: prod\n      API_KEY: never-show-this-value\n"
            "    steps:\n    - run: echo $TARGET\n"
            "  test:\n    environment: DEV\n    env:\n      TARGET: dev\n")
        self.call("index")
        view = self.call("trace", "api", "--variable", "TARGET")
        self.assertEqual(len(view["results"]["matches"]), 3)
        self.assertNotIn("never-show-this-value", json.dumps(self.call("analyze", "api")))
        db = self.base / ".devops-analyzer" / "analysis.sqlite3"
        self.assertNotIn(b"never-show-this-value", db.read_bytes())
        result = self.call("compare", "api", "--environments", "DEV,PROD")
        self.assertEqual(set(result["results"]["environments"]), {"DEV", "PROD"})

    def test_two_consumers_limit_and_bad_queries(self):
        app = repository(self.root / "app")
        (app / "test.sh").write_text("echo ok\n")
        for n in range(2):
            (app / f"ci{n}.yaml").write_text("steps:\n- bash: ./test.sh\n")
        self.call("index")
        result = self.call("consumers", "app/test.sh", "--limit", "1", code=3)
        self.assertIn("node_limit", json.dumps(result))
        self.call("trace", "app", code=2)
        self.call("compare", "app", "--environments", "DEV", code=2)
        self.call("search", "app", "--limit", "0", code=2)

    def test_qualified_target_and_template_inputs(self):
        app = repository(self.root / "apps" / "billing")
        lib = repository(self.root / "tools" / "shared")
        data = yaml.safe_load(self.file.read_text(encoding="utf-8"))
        data["aliases"] = {"standard": "tools/shared"}
        data["applications"] = {"billing-ci": "apps/billing/custom.yml"}
        self.file.write_text(yaml.safe_dump(data), encoding="utf-8")
        (app / "custom.yml").write_text(
            "steps:\n- template: compile.yml@standard\n  parameters:\n    environment: prod\n")
        (lib / "compile.yml").write_text(
            "parameters:\n- name: environment\n  default: dev\nsteps:\n- bash: mvn package\n")
        self.call("index")
        view = self.call("trace", "billing-ci", "--variable", "environment")
        result = view["results"]
        supplied = next(f["supplied_inputs"] for f in result["files"] if "supplied_inputs" in f)
        self.assertEqual(supplied[0]["default"], "dev")
        self.assertEqual(supplied[0]["callers"][0]["value"], "prod")
        reverse = self.call("consumers", "tools/shared")
        self.assertEqual(reverse["results"]["entries"], ["tools/shared/compile.yml"])


class ParserTests(unittest.TestCase):
    def test_export_and_artifact(self):
        export = {"process": {"phases": [{"name": "Build", "steps": [
            {"displayName": "compile", "inputs": {"filePath": "ci.ps1"}}]}]}}
        parsed = extract("build-export.json", json.dumps(export).encode())
        self.assertEqual(parsed["platform"], "azure-classic")
        self.assertEqual(parsed["calls"][0]["path"], "ci.ps1")
        action = extract(".github/workflows/build.yml", b"jobs:\n  build:\n    steps:\n"
                         b"    - uses: actions/upload-artifact@v4\n      with:\n        name: bundle\n")
        self.assertTrue(any(f["kind"] == "produces" and f["name"] == "bundle"
                            for f in action["facts"]))

    def test_platforms(self):
        cases = [
            ("azure-pipelines.yml", "steps:\n- template: build.yml", "azure", "template"),
            (".github/workflows/ci.yml", "jobs:\n  ci:\n    uses: org/lib/.github/workflows/share.yml@v1",
             "github", "action"),
            ("bitbucket-pipelines.yml", "pipelines:\n  default:\n    import: lib:main:build",
             "bitbucket", "import"),
            (".gitlab-ci.yml", "include:\n- project: org/lib\n  file: /common.yml", "gitlab", "include"),
            ("Jenkinsfile", "stage('build') { load 'ci.groovy' }", "jenkins", "script"),
        ]
        for path, source, platform, call in cases:
            with self.subTest(path=path):
                doc = extract(path, source.encode())
                self.assertEqual(doc["platform"], platform)
                self.assertEqual(doc["calls"][0]["kind"], call)
                self.assertGreater(doc["calls"][0]["line"], 0)

    def test_unsafe_yaml_is_inert(self):
        doc = extract("bad.yml", b"!!python/object/apply:os.system ['echo ignored']")
        self.assertEqual(doc["issues"], ["unsupported_yaml_shape"])
        self.assertTrue(extract("bad.yml", b"a: &a [*a]")["issues"])
