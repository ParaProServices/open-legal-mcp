"""Contract tests for token-free PyPI Trusted Publishing (.github/workflows/publish.yml)."""

from pathlib import Path
import re
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
WORKFLOW = WORKFLOWS_DIR / "publish.yml"
REGISTRY_WORKFLOW = WORKFLOWS_DIR / "publish-mcp-registry.yml"
CI_WORKFLOW = WORKFLOWS_DIR / "ci.yml"


class PublishWorkflowContractTests(unittest.TestCase):
    def test_all_workflows_pin_actions_set_permissions_and_disable_persist_credentials(self):
        workflow_files = sorted(WORKFLOWS_DIR.glob("*.yml"))
        self.assertGreaterEqual(len(workflow_files), 3)
        for wf in workflow_files:
            text = wf.read_text(encoding="utf-8")
            with self.subTest(workflow=wf.name):
                self.assertRegex(text, r"(?m)^permissions:", f"{wf.name} missing top-level permissions")
                uses_lines = re.findall(r"^\s*-?\s*uses:\s*([^\s#]+)", text, re.MULTILINE)
                self.assertTrue(uses_lines, f"{wf.name} has no action uses")
                for ref in uses_lines:
                    self.assertRegex(ref, r"^[^@]+@[0-9a-f]{40}$", f"{wf.name}: unpinned action ref: {ref}")
                if "actions/checkout@" in text:
                    self.assertIn(
                        "persist-credentials: false",
                        text,
                        f"{wf.name}: actions/checkout must set persist-credentials: false",
                    )

    def test_registry_workflow_guards_repo_ref_permissions_and_manifests(self):
        text = REGISTRY_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("permissions: {}", text)
        self.assertIn("github.repository == 'ParaProServices/open-legal-mcp'", text)
        self.assertIn("github.ref == 'refs/heads/main'", text)
        self.assertIn("github.run_attempt == 1", text)
        self.assertIn('test "$GITHUB_RUN_ATTEMPT" = 1', text)
        self.assertIn("src/legal_stdio.py", text)
        self.assertIn("server-ok-ora.json", text)
        self.assertIn("server-citation-check.json", text)
        # id-token: write must be scoped to the publish job, never at workflow top level.
        top_before_jobs = text.split("\njobs:\n", 1)[0]
        self.assertNotIn("id-token: write", top_before_jobs)
        self.assertIn("id-token: write", text)

    def test_publish_workflow_uses_trusted_publishing_without_tokens(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("permissions: {}", text)
        self.assertIn("environment: pypi", text)
        self.assertIn("id-token: write", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("git merge-base --is-ancestor", text)
        self.assertIn("workflows/ci.yml/runs", text)
        self.assertIn("event=push", text)
        self.assertIn('.event == "push"', text)
        self.assertIn("github.repository == 'ParaProServices/open-legal-mcp'", text)
        self.assertIn("github.ref_type == 'tag'", text)
        self.assertIn("github.run_attempt == 1", text)
        self.assertIn('test "$GITHUB_RUN_ATTEMPT" = 1', text)
        for forbidden in ("PYPI_API_TOKEN", "TWINE_PASSWORD", "UV_PUBLISH_TOKEN", "secrets."):
            self.assertNotIn(forbidden, text, f"workflow must not reference {forbidden}")

    def test_publish_workflow_pins_all_actions_to_full_commit_shas(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        uses_lines = re.findall(r"^\s*-?\s*uses:\s*([^\s#]+)", text, re.MULTILINE)
        self.assertEqual(len(uses_lines), 5)
        for ref in uses_lines:
            self.assertRegex(ref, r"^[^@]+@[0-9a-f]{40}$", f"unpinned action ref: {ref}")

    def test_publish_workflow_runs_single_pypi_publish_job_on_clean_package_dir(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(text.count("pypa/gh-action-pypi-publish@"), 1)
        self.assertIn("packages-dir: dist/open-legal-mcp/", text)
        self.assertIn('test "$(wc -l < SHA256SUMS)" -eq 2', text)
        self.assertIn("sha256sum -c SHA256SUMS", text)

    def test_publish_workflow_checks_package_name_version_and_server_manifests(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["name"], "open-legal-mcp")
        self.assertIn('proj["name"] != "open-legal-mcp"', text)
        self.assertIn("src/legal_stdio.py", text)
        self.assertIn("server-ok-ora.json", text)
        self.assertIn("server-citation-check.json", text)

    def test_publish_workflow_does_not_clash_with_mcp_registry_workflow(self):
        pypi_text = WORKFLOW.read_text(encoding="utf-8")
        reg_text = REGISTRY_WORKFLOW.read_text(encoding="utf-8")
        # publish-mcp-registry.yml stays manual workflow_dispatch only; never triggers on tags or uses pypi env.
        self.assertIn("workflow_dispatch:", reg_text)
        self.assertNotIn("tags:", reg_text)
        self.assertNotIn("environment: pypi", reg_text)
        self.assertNotIn("pypa/gh-action-pypi-publish", reg_text)
        # publish.yml triggers on v* tags and does not invoke mcp-publisher.
        self.assertIn('- "v*"', pypi_text)
        self.assertNotIn("mcp-publisher", pypi_text)
