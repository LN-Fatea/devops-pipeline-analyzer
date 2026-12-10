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
        self.assertTrue(self.call("search", "azure")["results"]["matches"])
        with patch("devops_analyzer.knowledge.Builder.build", side_effect=OSError):
            self.call("refresh", code=4)
        self.assertTrue(self.call("search", "azure")["results"]["matches"])
        path.unlink()
        self.call("refresh")
        self.assertEqual(self.call("search", "azure")["results"]["matches"], [])
        self.configure(exclude_repositories=["project"])
        self.call("search", "project", code=2)
        self.call("refresh")
        self.assertEqual(self.call("search", "project")["results"]["matches"], [])
