import json
import re
import tomllib
import unittest
from pathlib import Path

from legal_stdio import VERSION

ROOT = Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    def test_draft_launch_targets(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["version"], VERSION)
        self.assertEqual(project["license"], "MIT")
        self.assertIn("Repository", project["urls"])
        self.assertEqual(project["scripts"][project["name"]], "legal_stdio:main")
        self.assertTrue((ROOT / "MANIFEST.in").is_file())
        for filename, module in (
            ("server-ok-foia.json", "ok_clemency_foia_mcp"),
            ("server-citation-check.json", "citation_check_mcp"),
        ):
            draft = json.loads((ROOT / filename).read_bytes())
            self.assertFalse(draft["name"].startswith("org.example/"))
            self.assertEqual(draft["name"], "io.github.paraproservices/" + module)
            self.assertEqual(draft["version"], VERSION)
            self.assertEqual(
                draft["packages"],
                [
                    {
                        "registryType": "pypi",
                        "identifier": project["name"],
                        "version": VERSION,
                        "transport": {"type": "stdio"},
                        "packageArguments": [{"type": "positional", "value": module}],
                    }
                ],
            )
            self.assertEqual(project["scripts"][module], module + ":main")
            self.assertTrue((ROOT / "src" / module / "__main__.py").is_file())
            self.assertRegex(draft["name"], r"^[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+$")
            self.assertLessEqual(len(draft["description"]), 100)
            self.assertTrue(
                draft["$schema"].startswith("https://static.modelcontextprotocol.io/schemas/")
            )

    def test_public_text_files(self):
        readme = (ROOT / "README.md").read_text("utf-8")
        self.assertIn("MIT License", (ROOT / "LICENSE").read_text("utf-8"))
        self.assertIn("ABSTAIN_NOT_IN_LOCAL_CATALOG", readme)
        self.assertIn("python -m unittest discover -s tests -v", readme)
        self.assertNotIn("## E16", readme)
        self.assertNotIn("## E17", readme)
        self.assertNotIn("org.example/", readme)
        self.assertNotIn("remain public-domain official publications", readme)
        self.assertIn("retain their own copyright, access, and reuse terms", readme)
        self.assertIn("mcp-name: io.github.paraproservices/ok_clemency_foia_mcp", readme)
        self.assertIn("mcp-name: io.github.paraproservices/citation_check_mcp", readme)

    def test_client_configs(self):
        readme = (ROOT / "README.md").read_text("utf-8")
        section = readme.split("### Connect a client")[1].split("Both servers implement")[0]
        configs = re.findall(r"```(json|toml)\n(.*?)\n```", section, re.S)
        self.assertEqual(len(configs), 5)
        for client in ("Antigravity", "Claude Code", "Codex", "Cursor", "Grok CLI"):
            self.assertIn(f"#### {client}", section)
        for fmt, data in configs:
            servers = (
                json.loads(data)["mcpServers"]
                if fmt == "json"
                else tomllib.loads(data)["mcp_servers"]
            )
            self.assertEqual(set(servers), {"ok_clemency_foia", "citation_check"})
            self.assertEqual(servers["ok_clemency_foia"]["command"], "ok_clemency_foia_mcp")
            self.assertEqual(servers["citation_check"]["command"], "citation_check_mcp")
            for cfg in servers.values():
                self.assertEqual(cfg["args"], [])
                self.assertEqual(cfg.get("type", "stdio"), "stdio")
