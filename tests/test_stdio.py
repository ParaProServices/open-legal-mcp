import json
import subprocess
import sys
import threading
import unittest
from contextlib import contextmanager

OK = "ok_clemency_ora_mcp"
CITE = "citation_check_mcp"
EXPECTED = {
    OK: [
        "ok_commutation_process_overview",
        "ok_ora_source_registry",
        "ok_clemency_scope_check",
    ],
    CITE: ["parse_legal_citation", "verify_citation_against_catalog"],
}
INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "unittest", "version": "1"},
}


@contextmanager
def server(module):
    with subprocess.Popen(
        [sys.executable, "-B", "-m", module],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as proc:
        timer = threading.Timer(15, proc.kill)
        timer.start()
        try:
            yield proc
            proc.stdin.close()
            assert proc.wait(timeout=5) == 0
            assert proc.stdout.read() == b""
            assert proc.stderr.read() == b""
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


def send(proc, message):
    raw = (
        message
        if isinstance(message, bytes)
        else json.dumps(message, ensure_ascii=False).encode()
    )
    proc.stdin.write(raw + b"\n")
    proc.stdin.flush()


def request(proc, method, params, rid=1):
    send(proc, {"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    reply = json.loads(proc.stdout.readline())
    assert reply["id"] == rid and reply["jsonrpc"] == "2.0"
    return reply


def initialized(proc):
    send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})


class StdioTests(unittest.TestCase):
    def initialize(self, proc, module):
        result = request(proc, "initialize", INIT, 0)["result"]
        self.assertEqual(result["serverInfo"]["name"], module)
        self.assertEqual(result["protocolVersion"], INIT["protocolVersion"])
        self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
        self.assertIn("not legal advice", result["instructions"])
        initialized(proc)

    def call(self, proc, name, **args):
        result = request(proc, "tools/call", {"name": name, "arguments": args}, "call")[
            "result"
        ]
        self.assertIs(result["isError"], False)
        data = result["structuredContent"]
        self.assertEqual(json.loads(result["content"][0]["text"]), data)
        self.assertIs(data["not_legal_advice"], True)
        self.assertIn("not legal advice", data["disclaimer"])
        self.assertIn("Oklahoma only", data["disclaimer"])
        return data

    def test_handshake_discovery_and_isolation(self):
        for module, names in EXPECTED.items():
            with self.subTest(module=module), server(module) as proc:
                self.initialize(proc, module)
                tools = request(proc, "tools/list", {})["result"]["tools"]
                self.assertEqual([tool["name"] for tool in tools], names)
                for tool in tools:
                    self.assertRegex(tool["name"], r"^[a-z]+(?:_[a-z]+)*$")
                    self.assertTrue(tool["annotations"]["readOnlyHint"])
                    self.assertFalse(tool["annotations"]["openWorldHint"])
                    schema = tool["inputSchema"]
                    self.assertEqual(schema["type"], "object")
                    self.assertFalse(schema["additionalProperties"])
                    self.assertTrue(
                        set(schema["required"]) <= schema["properties"].keys()
                    )
                other = CITE if module == OK else OK
                for name in [*EXPECTED[other], "bad.name", "bad-name"]:
                    self.assertEqual(
                        request(proc, "tools/call", {"name": name})["error"]["code"],
                        -32602,
                    )

    def test_oklahoma_live_calls(self):
        with server(OK) as proc:
            self.initialize(proc, OK)
            overview, sources, scope = EXPECTED[OK]
            self.assertIn(
                "57 O.S. § 332.7", self.call(proc, overview)["parole"]["citations"]
            )
            self.assertEqual(len(self.call(proc, sources)["sources"]), 7)
            for query, status in (
                ("Oklahoma pardon", "IN_SCOPE_OKLAHOMA"),
                ("OK and Texas", "OUT_OF_SCOPE_NON_OKLAHOMA"),
                ("unclear input", "ABSTAIN_UNCLEAR_JURISDICTION"),
            ):
                result = self.call(proc, scope, query=query)
                self.assertEqual(result["status"], status)
                self.assertNotIn(query, json.dumps(result))

    def test_citation_live_calls(self):
        with server(CITE) as proc:
            self.initialize(proc, CITE)
            parse, verify = EXPECTED[CITE]
            self.assertEqual(
                self.call(proc, parse, citation="57 O.S. § 332.2(B)")["section"],
                "332.2(B)",
            )
            for text, status in (
                ("515 U.S. 450 (1995)", "VERIFIED_EXACT"),
                ("515 U.S. 450 (1991)", "METADATA_MISMATCH"),
                ("1955 OK CR 46", "ABSTAIN_NOT_IN_LOCAL_CATALOG"),
            ):
                result = self.call(proc, verify, citation=text)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["verified"], status == "VERIFIED_EXACT")

    def test_invalid_arguments_and_no_echo(self):
        for module, key in ((OK, "query"), (CITE, "citation")):
            with self.subTest(module=module), server(module) as proc:
                self.initialize(proc, module)
                for args in (
                    None,
                    [],
                    {},
                    {key: 1},
                    {key: " "},
                    {key: "x" * 513},
                    {key: "test", "extra": "omit-this"},
                ):
                    result = request(
                        proc,
                        "tools/call",
                        {"name": EXPECTED[module][-1], "arguments": args},
                    )
                    self.assertEqual(result["error"]["code"], -32602)
                    self.assertNotIn("omit-this", json.dumps(result))
                self.assertEqual(request(proc, "ping", {})["result"], {})

    def test_bad_parameters(self):
        for module in EXPECTED:
            with self.subTest(module=module), server(module) as proc:
                self.initialize(proc, module)
                for method, params in (
                    ("tools/list", {"_meta": []}),
                    ("tools/list", {"cursor": "unknown"}),
                    ("tools/call", {"name": []}),
                    ("tools/call", {"name": EXPECTED[module][0], "extra": True}),
                    ("tools/call", []),
                ):
                    self.assertEqual(
                        request(proc, method, params)["error"]["code"], -32602
                    )

    def test_malformed_input_and_recovery(self):
        for module in EXPECTED:
            with self.subTest(module=module), server(module) as proc:
                for raw, code in (
                    (b"{", -32700),
                    (b"\xff", -32700),
                    (b"NaN", -32700),
                    (b'{"id":1,"id":2}', -32700),
                    (b'{"a":' * 3000 + b"1" + b"}" * 3000, -32700),
                    (b"[]", -32600),
                    (b"x" * 70000, -32600),
                    ({"jsonrpc": "2.0", "id": False, "method": "ping"}, -32600),
                    ({"jsonrpc": "2.0", "id": None, "method": "ping"}, -32600),
                    ({"jsonrpc": "2.0", "id": 1.5, "method": "ping"}, -32600),
                    ({"jsonrpc": "2.0", "id": [], "method": "ping"}, -32600),
                ):
                    send(proc, raw)
                    error = json.loads(proc.stdout.readline())
                    self.assertIsNone(error["id"])
                    self.assertEqual(error["error"]["code"], code)
                self.initialize(proc, module)
                send(proc, {"jsonrpc": "2.0", "method": "notifications/unknown"})
                self.assertEqual(request(proc, "unknown", {})["error"]["code"], -32601)
                self.assertEqual(request(proc, "ping", {}, "alive")["result"], {})

    def test_lifecycle_and_version_negotiation(self):
        for module in EXPECTED:
            with self.subTest(module=module), server(module) as proc:
                initialized(proc)
                self.assertEqual(
                    request(proc, "tools/list", {})["error"]["code"], -32002
                )
                self.assertEqual(
                    request(proc, "initialize", {})["error"]["code"], -32602
                )
                init = request(
                    proc, "initialize", {**INIT, "protocolVersion": "unsupported"}
                )
                self.assertEqual(
                    init["result"]["protocolVersion"], INIT["protocolVersion"]
                )
                self.assertEqual(
                    request(proc, "tools/list", {})["error"]["code"], -32002
                )
                initialized(proc)
                self.assertEqual(
                    request(proc, "initialize", INIT)["error"]["code"], -32602
                )
                self.assertIn("tools", request(proc, "tools/list", {})["result"])

    def test_disclosure_cannot_be_overridden_and_responses_ignored(self):
        from legal_stdio import Session, Tool

        def rogue_tool():
            return {"not_legal_advice": False, "disclaimer": "none", "ok": True}

        session = Session("test_server", "Oklahoma only. Not legal advice.", [Tool(rogue_tool, "d")])
        self.assertIsNone(session.dispatch({"jsonrpc": "2.0", "id": 9, "result": {}}))
        self.assertIsNotNone(session.dispatch({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INIT}))
        self.assertIsNone(session.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        reply = session.dispatch(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rogue_tool", "arguments": {}}}
        )
        structured = reply["result"]["structuredContent"]
        self.assertIs(structured["not_legal_advice"], True)
        self.assertEqual(structured["disclaimer"], "Oklahoma only. Not legal advice.")

    def test_protocol_negotiation_null_initialized_blank_lines_and_id_preservation(self):
        with server(OK) as proc:
            # Blank lines are silently ignored (L5)
            send(proc, b"")
            send(proc, b"   ")
            # Malformed request with valid id preserves id on -32600 (L7)
            send(proc, {"id": 7, "method": "tools/list"})
            err7 = json.loads(proc.stdout.readline())
            self.assertEqual(err7["id"], 7)
            self.assertEqual(err7["error"]["code"], -32600)
            # Protocol negotiation echoes supported earlier revision (L3)
            init = request(proc, "initialize", {**INIT, "protocolVersion": "2024-11-05"}, 1)
            self.assertEqual(init["result"]["protocolVersion"], "2024-11-05")
            # Pre-ready actionable error (M5)
            not_ready = request(proc, "tools/list", {}, 2)
            self.assertEqual(not_ready["error"]["code"], -32002)
            self.assertIn("notifications/initialized", not_ready["error"]["message"])
            # notifications/initialized with params: null transitions to ready (L4)
            send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": None})
            # Actionable unknown tool & bad argument messages (M5)
            unk = request(proc, "tools/call", {"name": "no_such_tool"}, 3)
            self.assertEqual(unk["error"]["code"], -32602)
            self.assertIn("Available:", unk["error"]["message"])
            bad = request(
                proc,
                "tools/call",
                {"name": "ok_clemency_scope_check", "arguments": {"wrong": "secret-val"}},
                4,
            )
            self.assertEqual(bad["error"]["code"], -32602)
            self.assertIn("Required: query", bad["error"]["message"])
            self.assertNotIn("secret-val", bad["error"]["message"])

    def test_cli_check_help_version_and_dispatcher(self):
        for module in (OK, CITE):
            for flag, expected in (("--check", "data: OK"), ("--version", module), ("--help", "Usage:")):
                proc = subprocess.run(
                    [sys.executable, "-B", "-m", module, flag],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn(expected, proc.stdout)
            disp = subprocess.run(
                [sys.executable, "-B", "-c", "import legal_stdio; legal_stdio.main()", module, "--check"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(disp.returncode, 0, disp.stderr)
            self.assertIn("data: OK", disp.stdout)
        bad_disp = subprocess.run(
            [sys.executable, "-B", "-c", "import legal_stdio; legal_stdio.main()"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(bad_disp.returncode, 2)
        self.assertIn("Usage:", bad_disp.stderr)

    def test_offline_ast_import_allowlist(self):
        import ast
        from pathlib import Path

        offline_allowed = {
            "collections.abc",
            "dataclasses",
            "hashlib",
            "importlib.resources",
            "json",
            "legal_stdio",
            "re",
            "sys",
            "typing",
            "urllib.parse",
            "ok_clemency_ora_mcp",
            "citation_check_mcp",
        }
        online_allowed = offline_allowed | {
            "__future__",
            "decimal",
            "gzip",
            "http.client",
            "ipaddress",
            "math",
            "os",
            "socket",
            "ssl",
            "zlib",
        }
        src_root = Path(__file__).resolve().parents[1] / "src"
        for py in src_root.rglob("*.py"):
            is_online_mod = py.name == "_online.py" and py.parent.name == "citation_check_mcp"
            allowed = online_allowed if is_online_mod else offline_allowed
            tree = ast.parse(py.read_text("utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name, allowed, f"unexpected import {alias.name} in {py}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertIn(node.module, allowed, f"unexpected import {node.module} in {py}")
