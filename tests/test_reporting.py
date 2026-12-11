"""Disposable reporting fixtures for an approved test environment."""
from contextlib import redirect_stdout
import io
import json
import unittest

import yaml

import test_workspace as fixtures
from devops_analyzer import render
from devops_analyzer.cli import main


class ReportingTests(unittest.TestCase):
    call = fixtures.WorkspaceTests.call

    def setUp(self):
        fixtures.WorkspaceTests.setUp(self)
        self.repo = fixtures.repository(self.root / "private-fixture")
        self.workflow = self.repo / ".github/workflows/build.yml"
        self.workflow.parent.mkdir(parents=True)
        self.workflow.write_text(
            "on: push\npermissions: write-all\njobs:\n  publish:\n"
            "    environment: production\n    env:\n      API_KEY: synthetic-canary-value\n"
            "    steps:\n    - uses: actions/upload-artifact@v4\n"
            "      with:\n        name: bundle\n        java-version: '11'\n",
            encoding="utf-8")
        self.entry = self.workflow.relative_to(self.root).as_posix()
        self.generation = self.call("refresh")["generation"]
        self.rules = self.base / "rules.yaml"
        self.settings = {"severity": {"permissions": "critical"}, "minimum_versions": {"java": "17"},
                         "exceptions": [{"rule": "immutable_ref", "file": self.entry,
                                         "reason": "local-exception-note", "expires": "2099-12-31"}]}
        self.rules.write_text(yaml.safe_dump(self.settings), encoding="utf-8")

    def rendered(self, fmt):
        stream = io.StringIO()
        with redirect_stdout(stream):
            status = main(["report", self.entry, "--rules", str(self.rules),
                           "--config", str(self.file), "--format", fmt])
        self.assertEqual(status, 0)
        return stream.getvalue()

    def test_rules_and_disclosure(self):
        response = self.call("assess", self.entry, "--rules", str(self.rules))
        findings = {item["rule"]: item for item in response["results"]["findings"]}
        self.assertEqual(findings["permissions"]["severity"], "critical")
        self.assertEqual(findings["inline_value"]["outcome"], "fail")
        self.assertEqual(findings["runtime"]["outcome"], "fail")
        self.assertEqual(findings["immutable_ref"]["outcome"], "excepted")
        self.assertEqual(findings["approval"]["outcome"], "unknown")
        self.assertIsNone(response["results"]["run"])
        for fmt in ("json", "markdown", "html", "mermaid"):
            body = self.rendered(fmt)
            self.assertIn("critical", body)
            self.assertIn("excepted", body)
            self.assertNotIn("synthetic-canary-value", body)
            self.assertNotIn("local-exception-note", body)
        db = self.base / ".devops-analyzer" / "analysis.sqlite3"
        self.assertNotIn(b"synthetic-canary-value", db.read_bytes())

    def test_output_boundary(self):
        self.call("document", self.entry, "--output", "onboarding.md")
        dest = self.base / "reports" / "onboarding.md"
        content = dest.read_text(encoding="utf-8")
        self.assertIn("## Source register", content)
        self.call("document", self.entry, "--output", "onboarding.md", code=4)
        self.assertEqual(content, dest.read_text(encoding="utf-8"))
        for name in ("../bad.md", "bad.html", "AUX.md", "folder/name.md"):
            self.call("document", self.entry, "--output", name, code=2)
        self.call("report", self.entry, "--rules", str(self.workflow), code=4)

    def test_counts_only(self):
        response = self.call("diagnostics")
        self.assertTrue(all(type(v) is int for v in response["results"].values()))
        self.assertEqual(response["results"]["github"], 1)
        self.assertNotIn(self.generation, json.dumps(response))
        self.assertNotIn("private-fixture", json.dumps(response))
        self.assertNotIn(self.entry, json.dumps(response))
        self.call("diagnostics", "--format", "html", code=2)

    def test_safe_rendering(self):
        response = self.call("report", self.entry)
        hostile = 'test</script><img src=x onerror=alert(1)>|[x](javascript:alert(1))'
        response["results"]["entries"].append(hostile)
        response["results"]["sources"][0]["id"] = hostile
        for body in (render.html_page(response), render.markdown(response), render.mermaid(response)):
            self.assertNotIn("<img", body)
            self.assertNotIn('href="javascript:', body)
            if not body.startswith("<!doctype"):
                self.assertNotIn("](javascript:", body)
        self.assertIn("Content-Security-Policy", self.rendered("html"))

    def test_expiration_and_invalid_settings(self):
        self.settings["exceptions"][0]["expires"] = "2000-01-01"
        self.rules.write_text(yaml.safe_dump(self.settings))
        findings = self.call("assess", self.entry, "--rules", str(self.rules))["results"]["findings"]
        self.assertTrue(any(f["rule"] == "immutable_ref" and f["outcome"] == "fail" for f in findings))
        for invalid in ("severity: {unrecognized: high}", "minimum_versions: {java: 17}",
                        "exceptions: [{}]", "severity: {}\nseverity: {}"):
            self.rules.write_text(invalid)
            self.call("assess", self.entry, "--rules", str(self.rules), code=2)

    def test_run_scope_and_cost(self):
        path = self.base / "run.json"
        data = dict(entry=self.entry, generation=self.generation, run_id="sample-1",
                    production_approved=True, duration_seconds=43, cost=1.25, currency="USD")
        path.write_text(json.dumps(data))
        result = self.call("report", self.entry, "--run-evidence", str(path))["results"]
        self.assertEqual(result["run"]["cost"], 1.25)
        self.assertTrue(any(f["rule"] == "approval" and f["outcome"] == "pass" for f in result["findings"]))
        for invalid in ({"entry": "wrong"}, {"generation": "wrong"}, {"cost": -1},
                        {"duration_seconds": True}, {"currency": "bad"}):
            path.write_text(json.dumps(data | invalid))
            self.call("report", self.entry, "--run-evidence", str(path), code=2)

    def test_unresolved_reference(self):
        self.workflow.write_text("on: push\njobs:\n  build:\n    uses: ./missing.yml\n")
        self.call("refresh", code=3)
        result = self.call("report", self.entry, code=3)["results"]
        self.assertEqual(result["summary"]["unresolved"], 1)
        self.assertTrue(any(f["rule"] == "resolution" and f["outcome"] == "unknown"
                            for f in result["findings"]))
