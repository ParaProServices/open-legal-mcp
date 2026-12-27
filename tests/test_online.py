"""Mocked tests for opt-in citation_check_mcp --online mode (zero live/paid calls)."""

from __future__ import annotations

import gzip
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import unittest
import zlib
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import patch

from citation_check_mcp import _online
from citation_check_mcp._online import HttpResponse, build_online_tools, post_https

INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "unittest", "version": "1"},
}


@contextmanager
def online_server(*extra_args: str, env_overrides: dict[str, str] | None = None):
    env = dict(os.environ)
    env.pop("COURTLISTENER_API_TOKEN", None)
    env.pop("EXA_API_KEY", None)
    if env_overrides:
        env.update(env_overrides)
    with subprocess.Popen(
        [sys.executable, "-B", "-m", "citation_check_mcp", *extra_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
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


def _send(proc, message):
    proc.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
    proc.stdin.flush()


def _request(proc, method, params, rid=1):
    _send(proc, {"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    reply = json.loads(proc.stdout.readline())
    assert reply["id"] == rid and reply["jsonrpc"] == "2.0"
    return reply


def _make_tools(post_fn, *, max_budget: Decimal | None = Decimal("0.05")):
    tools, guard = build_online_tools(max_budget_usd=max_budget, post_fn=post_fn)
    by_name = {t.function.__name__: t.function for t in tools}
    return by_name["verify_citation_online"], by_name["search_public_legal_web"], guard


class OnlineCliAndIsolationTests(unittest.TestCase):
    def test_offline_default_does_not_import_online_module(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "import sys, citation_check_mcp; "
                    "citation_check_mcp.main(['--check']); "
                    "assert 'citation_check_mcp._online' not in sys.modules; "
                    "assert 'http.client' not in sys.modules; "
                    "assert 'ssl' not in sys.modules"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("data: OK", proc.stdout)

    def test_ok_clemency_ora_mcp_rejects_online_flag(self):
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "ok_clemency_ora_mcp", "--online"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Usage:", proc.stderr)

    def test_cli_flag_validation_and_online_check_never_prints_secrets(self):
        for bad_args in (
            ["--max-budget-usd", "0.05"],
            ["--online", "--max-budget-usd", "0"],
            ["--online", "--max-budget-usd", "-1"],
            ["--online", "--max-budget-usd", "nan"],
            ["--online", "--max-budget-usd", "inf"],
            ["--online", "--max-budget-usd", "abc"],
            ["--online", "--max-budget-usd"],
            ["--online", "--unknown-flag"],
        ):
            with self.subTest(args=bad_args):
                proc = subprocess.run(
                    [sys.executable, "-B", "-m", "citation_check_mcp", *bad_args],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(proc.returncode, 2)

        secret_cl = "cl-secret-do-not-print-991"
        secret_exa = "exa-secret-do-not-print-882"
        env = dict(os.environ)
        env["COURTLISTENER_API_TOKEN"] = secret_cl
        env["EXA_API_KEY"] = secret_exa
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "citation_check_mcp",
                "--check",
                "--online",
                "--max-budget-usd",
                "0.05",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("data: OK", proc.stdout)
        self.assertIn("verify_citation_online", proc.stdout)
        self.assertIn("search_public_legal_web", proc.stdout)
        self.assertIn("COURTLISTENER_API_TOKEN=set", proc.stdout)
        self.assertIn("EXA_API_KEY=set", proc.stdout)
        self.assertIn("per-process cap; resets on server restart", proc.stdout)
        self.assertNotIn(secret_cl, proc.stdout + proc.stderr)
        self.assertNotIn(secret_exa, proc.stdout + proc.stderr)

    def test_online_stdio_handshake_exposes_four_tools_and_privacy_warnings(self):
        with online_server("--online", "--max-budget-usd", "0.05") as proc:
            init = _request(proc, "initialize", INIT, 0)["result"]
            self.assertIn("not legal advice", init["instructions"])
            self.assertIn("CourtListener", init["instructions"])
            self.assertIn("Exa", init["instructions"])
            self.assertIn("Never submit client names", init["instructions"])
            _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

            tools = _request(proc, "tools/list", {}, 1)["result"]["tools"]
            by_name = {t["name"]: t for t in tools}
            self.assertEqual(
                list(by_name),
                [
                    "parse_legal_citation",
                    "verify_citation_against_catalog",
                    "verify_citation_online",
                    "search_public_legal_web",
                ],
            )
            self.assertFalse(by_name["parse_legal_citation"]["annotations"]["openWorldHint"])
            self.assertFalse(by_name["verify_citation_against_catalog"]["annotations"]["openWorldHint"])
            self.assertTrue(by_name["verify_citation_online"]["annotations"]["openWorldHint"])
            self.assertTrue(by_name["search_public_legal_web"]["annotations"]["openWorldHint"])
            self.assertIn("found, not verified", by_name["search_public_legal_web"]["description"])
            self.assertIn("resets on server restart", by_name["search_public_legal_web"]["description"])

            # Calling without env keys returns structured unconfigured responses (no crash, no network).
            cl_res = _request(
                proc,
                "tools/call",
                {"name": "verify_citation_online", "arguments": {"citation": "576 U.S. 644"}},
                2,
            )["result"]["structuredContent"]
            self.assertEqual(cl_res["status"], "UNCONFIGURED_MISSING_TOKEN")
            self.assertIs(cl_res["verified"], False)

            exa_res = _request(
                proc,
                "tools/call",
                {"name": "search_public_legal_web", "arguments": {"query": "Obergefell v Hodges"}},
                3,
            )["result"]["structuredContent"]
            self.assertEqual(exa_res["status"], "UNCONFIGURED_MISSING_KEY")
            self.assertIs(exa_res["verified"], False)


class PostHttpsGuardTests(unittest.TestCase):
    def test_host_scheme_port_crlf_and_private_ip_guards(self):
        with self.assertRaisesRegex(ValueError, "Only https://"):
            post_https("http://api.exa.ai/search", b"{}", {}, frozenset({"api.exa.ai"}))
        with self.assertRaisesRegex(ValueError, "Host not in allowlist"):
            post_https("https://evil.example/search", b"{}", {}, frozenset({"api.exa.ai"}))
        with self.assertRaisesRegex(ValueError, "port 443"):
            post_https("https://api.exa.ai:8443/search", b"{}", {}, frozenset({"api.exa.ai"}))

        secret = "sk-header-leak-check"
        with self.assertRaises(ValueError) as ctx:
            post_https(
                "https://api.exa.ai/search",
                b"{}",
                {"x-api-key": f"{secret}\r\nX-Injected: 1"},
                frozenset({"api.exa.ai"}),
            )
        self.assertNotIn(secret, str(ctx.exception))

        for private_ip in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "::1"):
            with self.subTest(ip=private_ip):
                with patch.object(
                    socket,
                    "getaddrinfo",
                    return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", (private_ip, 443))],
                ):
                    with self.assertRaisesRegex(ValueError, "non-public IP"):
                        post_https("https://api.exa.ai/search", b"{}", {}, frozenset({"api.exa.ai"}))

    def test_refuses_redirects_and_decodes_gzip(self):
        class FakeResp:
            def __init__(self, status: int, headers: list[tuple[str, str]], chunks: list[bytes]):
                self.status = status
                self._headers = headers
                self._chunks = list(chunks)

            def getheaders(self):
                return self._headers

            def read(self, _n: int = 65536):
                return self._chunks.pop(0) if self._chunks else b""

        class FakeConn:
            resp = None

            def __init__(self, *args, **kwargs):
                pass

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                return self.resp

            def close(self):
                pass

        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                FakeConn.resp = FakeResp(code, [("Location", "https://evil.example/")], [])
                with (
                    patch.object(socket, "getaddrinfo", return_value=public_dns),
                    patch.object(_online, "_PinnedHTTPSConnection", FakeConn),
                ):
                    with self.assertRaisesRegex(ValueError, "Refused HTTP redirect"):
                        post_https("https://api.exa.ai/search", b"{}", {}, frozenset({"api.exa.ai"}))

        gz = gzip.compress(b'{"results": []}')
        FakeConn.resp = FakeResp(200, [("Content-Encoding", "gzip")], [gz])
        with (
            patch.object(socket, "getaddrinfo", return_value=public_dns),
            patch.object(_online, "_PinnedHTTPSConnection", FakeConn),
        ):
            res = post_https("https://api.exa.ai/search", b"{}", {}, frozenset({"api.exa.ai"}))
        self.assertEqual(res.status, 200)
        self.assertEqual(res.body, '{"results": []}')


class CourtListenerVerificationTests(unittest.TestCase):
    def _cl_ok(self, clusters, *, status=200, citation="576 U.S. 644", normalized=None):
        return HttpResponse(
            status=200,
            headers={},
            body=json.dumps(
                [
                    {
                        "citation": citation,
                        "normalized_citations": normalized or [citation],
                        "status": status,
                        "clusters": clusters,
                    }
                ]
            ),
        )

    def test_verified_with_matching_case_name_and_normal_variations(self):
        cases = [
            (
                "576 U.S. 644",
                "Obergefell v. Hodges",
                {
                    "case_name": "Obergefell v. Hodges",
                    "case_name_full": "James Obergefell, et al. v. Richard Hodges, Director, Ohio Department of Health",
                    "date_filed": "2015-06-26",
                    "absolute_url": "/opinion/2812209/obergefell-v-hodges/",
                    "docket": "https://www.courtlistener.com/api/rest/v4/dockets/4151/",
                },
            ),
            (
                "2024 OK CR 10",
                "State v. Smith",
                {
                    "case_name": "State of Oklahoma v. Smith",
                    "date_filed": "2024-04-01",
                    "absolute_url": "/opinion/99999/state-of-oklahoma-v-smith/",
                },
            ),
            (
                "2024 OK CR 10",
                "State of Oklahoma v. Smith",
                {
                    "case_name": "State v. Smith",
                    "date_filed": "2024-04-01",
                    "absolute_url": "/opinion/99999/state-v-smith/",
                },
            ),
            (
                "514 U.S. 549",
                "U.S. v. Lopez",
                {
                    "case_name": "United States v. Alfonso Lopez, Jr.",
                    "date_filed": "1995-04-26",
                    "absolute_url": "/opinion/117927/united-states-v-lopez/",
                },
            ),
        ]
        for cit, name, cluster in cases:
            with self.subTest(citation=cit, case_name=name):
                captured = {}

                def fake_post(url, body, headers, allowed, timeout):
                    captured["url"] = url
                    captured["body"] = body.decode("utf-8")
                    captured["headers"] = headers
                    captured["allowed"] = allowed
                    return self._cl_ok([cluster], citation=cit)

                verify, _, _ = _make_tools(fake_post)
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify(cit, case_name=name)
                self.assertEqual(res["status"], "VERIFIED_COURTLISTENER")
                self.assertIs(res["verified"], True)
                self.assertIs(res["case_name_checked"], True)
                self.assertIsNone(res["court"])  # Never guessed from reporter or docket URL
                self.assertEqual(captured["allowed"], frozenset({"www.courtlistener.com"}))
                self.assertEqual(captured["headers"]["Authorization"], "Token cl-tok")
                self.assertIn("volume=", captured["body"])

    def test_wrong_case_name_on_real_citation_returns_case_name_mismatch(self):
        mismatches = [
            ("576 U.S. 644", "Miranda v. Arizona", "Obergefell v. Hodges"),
            ("576 U.S. 644", "Smith v. Hodges", "Obergefell v. Hodges"),
            ("2024 OK CR 10", "State v. Jones", "State of Oklahoma v. Smith"),
            ("2024 OK CR 10", "State of Texas v. Smith", "State of Oklahoma v. Smith"),
            # Government party must never match a company, city, or agency sharing leading words.
            ("576 U.S. 644", "Johnson v. United States", "Johnson v. United States Steel Corp."),
            ("576 U.S. 644", "United States v. Smith", "United States Fidelity & Guaranty Co. v. Smith"),
            ("2024 OK 10", "Smith v. Oklahoma", "Smith v. Oklahoma City"),
            ("576 U.S. 644", "Smith v. Texas", "Smith v. Texas Instruments, Inc."),
            ("576 U.S. 644", "Smith v. California", "Smith v. California Coastal Commission"),
            ("2024 OK 10", "Smith v. State", "Smith v. State Farm Insurance Co."),
        ]
        for cit, bad_name, real_name in mismatches:
            with self.subTest(bad_name=bad_name, real_name=real_name):
                cluster = {
                    "case_name": real_name,
                    "date_filed": "2015-06-26",
                    "absolute_url": "/opinion/2812209/obergefell-v-hodges/",
                }
                verify, _, _ = _make_tools(
                    lambda *a, _cl=cluster, _c=cit: self._cl_ok([_cl], citation=_c)
                )
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify(cit, case_name=bad_name)
                self.assertEqual(res["status"], "CASE_NAME_MISMATCH")
                self.assertIs(res["verified"], False)
                self.assertIs(res["case_name_checked"], True)
                self.assertIs(res["case_name_matched"], False)
                self.assertEqual(res["courtlistener_case_name"], real_name)

    def test_smith_v_state_matches_state_of_oklahoma_and_short_person_names_match(self):
        matches = [
            ("2024 OK CR 10", "Smith v. State", "Smith v. State of Oklahoma"),
            ("2024 OK CR 10", "Smith v. Oklahoma", "Smith v. State of Oklahoma"),
            ("576 U.S. 644", "Obergefell v. Hodges", "James Obergefell v. Richard Hodges"),
        ]
        for cit, supplied, real_name in matches:
            with self.subTest(supplied=supplied, real_name=real_name):
                cluster = {"case_name": real_name, "date_filed": "2024-01-01"}
                verify, _, _ = _make_tools(
                    lambda *a, _cl=cluster, _c=cit: self._cl_ok([_cl], citation=_c)
                )
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify(cit, case_name=supplied)
                self.assertEqual(res["status"], "VERIFIED_COURTLISTENER")
                self.assertIs(res["verified"], True)
                self.assertIs(res["case_name_checked"], True)

    def test_omitted_case_name_states_name_not_checked_and_court_never_guessed(self):
        cluster = {
            "case_name": "Obergefell v. Hodges",
            "date_filed": "2015-06-26",
            "absolute_url": "/opinion/2812209/obergefell-v-hodges/",
            "docket": "https://www.courtlistener.com/api/rest/v4/dockets/4151/",
        }
        verify, _, _ = _make_tools(lambda *a: self._cl_ok([cluster]))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res = verify("576 U.S. 644", court="Supreme Court of the United States")
        self.assertEqual(res["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(res["verified"], True)
        self.assertIs(res["case_name_checked"], False)
        self.assertIs(res["court_checked"], False)
        self.assertIsNone(res["court"])
        self.assertIn("case name was not checked", res["note"])
        self.assertIn("supplied court was not checked", res["note"])

    def test_court_checked_only_when_reply_includes_court(self):
        cluster = {
            "case_name": "Obergefell v. Hodges",
            "court": "Supreme Court of the United States",
            "date_filed": "2015-06-26",
            "absolute_url": "/opinion/2812209/obergefell-v-hodges/",
        }
        verify, _, _ = _make_tools(lambda *a: self._cl_ok([cluster]))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            ok = verify("576 U.S. 644", case_name="Obergefell v. Hodges", court="SCOTUS")
            bad = verify("576 U.S. 644", case_name="Obergefell v. Hodges", court="Oklahoma Supreme Court")
        self.assertEqual(ok["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(ok["verified"], True)
        self.assertIs(ok["court_checked"], True)
        self.assertEqual(ok["court"], "Supreme Court of the United States")
        self.assertEqual(bad["status"], "COURT_MISMATCH")
        self.assertIs(bad["verified"], False)
        self.assertEqual(bad["court"], "Supreme Court of the United States")

    def test_generic_court_names_set_court_checked_false_and_note_unchecked(self):
        ok_cca_cluster = {
            "case_name": "State of Oklahoma v. Smith",
            "court": "Oklahoma Court of Criminal Appeals",
            "date_filed": "2024-04-01",
            "absolute_url": "/opinion/12345/state-v-smith/",
        }
        verify, _, _ = _make_tools(lambda *a: self._cl_ok([ok_cca_cluster], citation="2024 OK CR 10"))
        for generic in ("Court", "Circuit", "Oklahoma", "Court of Appeals", "Supreme Court", "District Court"):
            with self.subTest(generic_court=generic):
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify("2024 OK CR 10", case_name="State v. Smith", court=generic)
                self.assertEqual(res["status"], "VERIFIED_COURTLISTENER")
                self.assertIs(res["verified"], True)
                self.assertIs(res["court_checked"], False)
                self.assertEqual(res["court"], "Oklahoma Court of Criminal Appeals")
                self.assertIn("too general", res["note"])
                self.assertIn("not checked", res["note"])

        # Specific matching alias still checks and verifies; specific wrong court still mismatches.
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            exact = verify("2024 OK CR 10", case_name="State v. Smith", court="Okla. Crim. App.")
            wrong = verify("2024 OK CR 10", case_name="State v. Smith", court="Oklahoma Supreme Court")
        self.assertEqual(exact["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(exact["court_checked"], True)
        self.assertEqual(wrong["status"], "COURT_MISMATCH")
        self.assertIs(wrong["verified"], False)

    def test_numbered_federal_and_dc_circuits_match_and_distinct_circuits_mismatch(self):
        numbered = (
            (1, "First", ("First Circuit", "1st Cir.", "1st Circuit", "U.S. 1st Cir.", "ca1", "First Circuit Court of Appeals", "Court of Appeals, First Circuit", "1st Cir. Ct. App.")),
            (2, "Second", ("Second Circuit", "2d Cir.", "2nd Cir.", "ca2", "Second Circuit Court of Appeals", "Court of Appeals, Second Circuit", "2d Cir. Ct. App.")),
            (3, "Third", ("Third Circuit", "3d Cir.", "3rd Cir.", "ca3", "Third Circuit Court of Appeals", "Court of Appeals, Third Circuit", "3d Cir. Ct. App.")),
            (4, "Fourth", ("Fourth Circuit", "4th Cir.", "ca4", "Fourth Circuit Court of Appeals", "Court of Appeals, Fourth Circuit", "4th Cir. Ct. App.")),
            (5, "Fifth", ("Fifth Circuit", "5th Cir.", "ca5", "Fifth Circuit Court of Appeals", "Court of Appeals, Fifth Circuit", "5th Cir. Ct. App.")),
            (6, "Sixth", ("Sixth Circuit", "6th Cir.", "ca6", "Sixth Circuit Court of Appeals", "Court of Appeals, Sixth Circuit", "6th Cir. Ct. App.")),
            (7, "Seventh", ("Seventh Circuit", "7th Cir.", "ca7", "Seventh Circuit Court of Appeals", "Court of Appeals, Seventh Circuit", "7th Cir. Ct. App.")),
            (8, "Eighth", ("Eighth Circuit", "8th Cir.", "ca8", "Eighth Circuit Court of Appeals", "Court of Appeals, Eighth Circuit", "8th Cir. Ct. App.")),
            (9, "Ninth", ("Ninth Circuit", "9th Cir.", "ca9", "Ninth Circuit Court of Appeals", "Court of Appeals, Ninth Circuit", "9th Cir. Ct. App.")),
            (10, "Tenth", ("Tenth Circuit", "10th Cir.", "10th Circuit", "U.S. 10th Cir.", "ca10", "Tenth Circuit Court of Appeals", "Court of Appeals, Tenth Circuit", "10th Cir. Ct. App.")),
            (11, "Eleventh", ("Eleventh Circuit", "11th Cir.", "ca11", "Eleventh Circuit Court of Appeals", "Court of Appeals, Eleventh Circuit", "11th Cir. Ct. App.")),
        )
        for _num, word, forms in numbered:
            for returned in (
                f"Court of Appeals for the {word} Circuit",
                f"United States Court of Appeals for the {word} Circuit",
            ):
                cluster = {
                    "case_name": "United States v. Smith",
                    "court": returned,
                    "date_filed": "2024-01-15",
                }
                verify, _, _ = _make_tools(
                    lambda *a, _cl=cluster: self._cl_ok([_cl], citation="100 F.4th 1")
                )
                for supplied in forms:
                    with self.subTest(supplied=supplied, returned=returned):
                        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                            res = verify("100 F.4th 1", case_name="United States v. Smith", court=supplied)
                        self.assertEqual(res["status"], "VERIFIED_COURTLISTENER")
                        self.assertIs(res["verified"], True)
                        self.assertIs(res["court_checked"], True)

        # Federal and D.C. Circuits match across word orders with and without "United States".
        special_cases = (
            ("Federal Circuit", "Court of Appeals for the Federal Circuit"),
            ("Fed. Cir.", "United States Court of Appeals for the Federal Circuit"),
            ("Federal Circuit Court of Appeals", "Court of Appeals for the Federal Circuit"),
            ("Court of Appeals, Federal Circuit", "United States Court of Appeals for the Federal Circuit"),
            ("Fed. Cir. Ct. App.", "Court of Appeals for the Federal Circuit"),
            ("cafc", "Court of Appeals for the Federal Circuit"),
            ("D.C. Circuit", "Court of Appeals for the District of Columbia Circuit"),
            ("DC Circuit", "United States Court of Appeals for the D.C. Circuit"),
            ("D.C. Circuit Court of Appeals", "Court of Appeals for the District of Columbia Circuit"),
            ("Court of Appeals, D.C. Circuit", "United States Court of Appeals for the District of Columbia Circuit"),
            ("D.C. Cir. Ct. App.", "Court of Appeals for the District of Columbia Circuit"),
            ("cadc", "Court of Appeals for the D.C. Circuit"),
        )
        for supplied, returned in special_cases:
            with self.subTest(supplied=supplied, returned=returned):
                cluster = {"case_name": "United States v. Smith", "court": returned}
                verify, _, _ = _make_tools(
                    lambda *a, _cl=cluster: self._cl_ok([_cl], citation="100 F.4th 1")
                )
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify("100 F.4th 1", case_name="United States v. Smith", court=supplied)
                self.assertEqual(res["status"], "VERIFIED_COURTLISTENER")
                self.assertIs(res["court_checked"], True)

        # Two different circuits or non-circuit courts mentioning a circuit must never match.
        mismatches = (
            ("Tenth Circuit", "Court of Appeals for the Ninth Circuit"),
            ("First Circuit", "Court of Appeals for the Eleventh Circuit"),
            ("10th Cir.", "United States Court of Appeals for the Fifth Circuit"),
            ("Tenth Circuit", "Court of Appeals for the Federal Circuit"),
            ("Tenth Circuit", "Court of Appeals for the District of Columbia Circuit"),
            ("Federal Circuit", "Court of Appeals for the District of Columbia Circuit"),
            ("Tenth Circuit Bankruptcy Appellate Panel", "Court of Appeals for the Tenth Circuit"),
            ("Tenth Circuit Bankruptcy Appellate Panel", "United States Court of Appeals for the Tenth Circuit"),
            ("United States District Court for the Tenth Circuit", "Court of Appeals for the Tenth Circuit"),
            ("United States District Court for the Tenth Circuit", "United States Court of Appeals for the Tenth Circuit"),
        )
        for supplied, returned in mismatches:
            with self.subTest(mismatch_supplied=supplied, mismatch_returned=returned):
                cluster = {"case_name": "United States v. Smith", "court": returned}
                verify, _, _ = _make_tools(
                    lambda *a, _cl=cluster: self._cl_ok([_cl], citation="100 F.4th 1")
                )
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify("100 F.4th 1", case_name="United States v. Smith", court=supplied)
                self.assertEqual(res["status"], "COURT_MISMATCH")
                self.assertIs(res["verified"], False)
                self.assertIs(res["court_checked"], True)

    def test_multiple_citations_in_text_returns_multiple_citations_never_verifies(self):
        multi_reply = HttpResponse(
            status=200,
            headers={},
            body=json.dumps(
                [
                    {
                        "citation": "576 U.S. 644",
                        "normalized_citations": ["576 U.S. 644"],
                        "status": 200,
                        "clusters": [{"case_name": "Obergefell v. Hodges"}],
                    },
                    {
                        "citation": "999 U.S. 999",
                        "normalized_citations": ["999 U.S. 999"],
                        "status": 404,
                        "clusters": [],
                    },
                ]
            ),
        )
        captured_body = {}

        def fake_post(url, body, headers, allowed, timeout):
            captured_body["raw"] = body.decode("utf-8")
            return multi_reply

        verify, _, _ = _make_tools(fake_post)
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res = verify("576 U.S. 644 and 999 U.S. 999")
        self.assertIn("text=", captured_body["raw"])
        self.assertEqual(res["status"], "MULTIPLE_CITATIONS")
        self.assertIs(res["verified"], False)
        self.assertEqual(res["citations_found"], ["576 U.S. 644", "999 U.S. 999"])

    def test_not_found_ambiguous_bad_format_rate_limit_auth_statute_and_transport_errors(self):
        # Statute abstains without network calls.
        calls = []

        def count_post(*args):
            calls.append(args)
            return self._cl_ok([])

        verify_s, _, _ = _make_tools(count_post)
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            statute = verify_s("57 O.S. § 332.2")
        self.assertEqual(statute["status"], "UNSUPPORTED_STATUTE")
        self.assertIs(statute["verified"], False)
        self.assertEqual(calls, [])

        # 404 not found never claims "does not exist".
        verify_404, _, _ = _make_tools(lambda *a: self._cl_ok([], status=404))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            nf = verify_404("999 U.S. 999")
        self.assertEqual(nf["status"], "NOT_FOUND")
        self.assertIs(nf["verified"], False)
        self.assertIn("does not prove the case does not exist", nf["note"])

        # 300 ambiguous lists candidates.
        verify_300, _, _ = _make_tools(
            lambda *a: self._cl_ok(
                [{"case_name": "Case A"}, {"case_name": "Case B"}],
                status=300,
            )
        )
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            amb = verify_300("1 U.S. 1")
        self.assertEqual(amb["status"], "AMBIGUOUS_MULTIPLE_MATCHES")
        self.assertIs(amb["verified"], False)
        self.assertEqual(len(amb["candidates"]), 2)

        # 400 unrecognized format.
        verify_400, _, _ = _make_tools(lambda *a: self._cl_ok([], status=400))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            self.assertEqual(verify_400("123 FakeRep 45")["status"], "UNRECOGNIZED_FORMAT")

        # HTTP 429 rate limited with wait_util.
        verify_429, _, _ = _make_tools(
            lambda *a: HttpResponse(429, {}, json.dumps({"wait_util": "2026-12-23T21:00:00Z"}))
        )
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            rl = verify_429("576 U.S. 644")
        self.assertEqual(rl["status"], "RATE_LIMITED")
        self.assertEqual(rl["wait_until"], "2026-12-23T21:00:00Z")

        # HTTP 401 auth error.
        verify_401, _, _ = _make_tools(lambda *a: HttpResponse(401, {}, "unauthorized"))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            self.assertEqual(verify_401("576 U.S. 644")["status"], "AUTH_ERROR")

        # Broken HTTP/gzip/timeout errors never crash and always redact token.
        secret = "cl-secret-transport-err"
        for exc in (
            TimeoutError(f"timed out {secret}"),
            http.client.IncompleteRead(b"partial"),
            http.client.BadStatusLine(f"bad line {secret}"),
            EOFError("truncated gzip"),
            zlib.error("bad gzip"),
            OSError(f"conn reset {secret}"),
        ):
            with self.subTest(exc=type(exc).__name__):
                def boom(*_args, _e=exc):
                    raise _e

                verify_err, _, _ = _make_tools(boom)
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": secret}, clear=True):
                    res = verify_err("576 U.S. 644")
                self.assertEqual(res["status"], "SERVICE_UNAVAILABLE")
                self.assertIs(res["verified"], False)
                self.assertNotIn(secret, json.dumps(res))


class ExaLegalSearchTests(unittest.TestCase):
    def test_found_not_verified_always_unverified_and_skips_malformed_urls(self):
        captured = {}

        def fake_post(url, body, headers, allowed, timeout):
            captured["url"] = url
            captured["payload"] = json.loads(body.decode("utf-8"))
            captured["headers"] = headers
            captured["allowed"] = allowed
            return HttpResponse(
                status=200,
                headers={},
                body=json.dumps(
                    {
                        "results": [
                            {
                                "title": "Obergefell v. Hodges | Legal Information Institute",
                                "url": "https://www.law.cornell.edu/supremecourt/text/14-556",
                                "publishedDate": "2015-06-26",
                                "author": "U.S. Supreme Court",
                                "highlights": ["The right to marry is a fundamental right."],
                            },
                            {"title": "Bad IPv6", "url": "https://[bad-ipv6/page"},
                            {"title": "Bad Port", "url": "https://example.org:99999/page"},
                        ],
                        "costDollars": {"total": 0.007},
                    }
                ),
            )

        _, search, _ = _make_tools(fake_post, max_budget=Decimal("0.02"))
        with patch.dict(os.environ, {"EXA_API_KEY": "exa-key"}, clear=True):
            res = search("Obergefell v. Hodges opinion", num_results="5", search_type="auto")
        self.assertEqual(res["status"], "FOUND_NOT_VERIFIED")
        self.assertIs(res["verified"], False)
        self.assertEqual(res["verification_status"], "found_not_verified")
        self.assertEqual(res["source_kind"], "web_search")
        self.assertEqual(res["pricing_as_of"], "2026-12-23")
        self.assertEqual(res["budget"]["scope"], "per_process_resets_on_restart")
        self.assertEqual(len(res["results"]), 1)
        self.assertEqual(res["results"][0]["url"], "https://www.law.cornell.edu/supremecourt/text/14-556")
        self.assertEqual(captured["allowed"], frozenset({"api.exa.ai"}))
        self.assertEqual(captured["headers"]["x-api-key"], "exa-key")
        self.assertNotIn("summary", captured["payload"].get("contents", {}))

    def test_zero_hits_returns_not_found_and_never_proves_absence(self):
        _, search, _ = _make_tools(
            lambda *a: HttpResponse(200, {}, json.dumps({"results": [], "costDollars": {"total": 0.007}})),
            max_budget=Decimal("0.02"),
        )
        with patch.dict(os.environ, {"EXA_API_KEY": "exa-key"}, clear=True):
            res = search("nonexistent obscure query")
        self.assertEqual(res["status"], "NOT_FOUND")
        self.assertIs(res["verified"], False)
        self.assertEqual(res["verification_status"], "not_found")
        self.assertIn("does not prove", res["note"])

    def test_budget_fail_closed_reconcile_timeout_counted_and_zero_retries(self):
        calls = []

        def fake_post(url, body, headers, allowed, timeout):
            calls.append(json.loads(body.decode("utf-8"))["query"])
            if len(calls) == 1:
                # Reports higher cost than 0.007 estimate -> reconciled upward to 0.012.
                return HttpResponse(
                    200,
                    {},
                    json.dumps(
                        {
                            "results": [{"title": "Doc", "url": "https://example.org/doc"}],
                            "costDollars": {"total": 0.012},
                        }
                    ),
                )
            raise TimeoutError("exa timed out")

        # Without budget configured: zero calls.
        _, unbudgeted, _ = _make_tools(fake_post, max_budget=None)
        with patch.dict(os.environ, {"EXA_API_KEY": "exa-key"}, clear=True):
            nb = unbudgeted("q0")
        self.assertEqual(nb["status"], "BUDGET_NOT_CONFIGURED")
        self.assertEqual(calls, [])

        # Cap $0.020: call 1 costs $0.012 (reconciled), call 2 reserves $0.007 -> $0.019 and times out (kept!),
        # call 3 needs $0.007 -> would reach $0.026 > $0.020 -> BUDGET_EXCEEDED without sending!
        _, search, _ = _make_tools(fake_post, max_budget=Decimal("0.020"))
        with patch.dict(os.environ, {"EXA_API_KEY": "exa-key"}, clear=True):
            r1 = search("q1")
            r2 = search("q2")
            r3 = search("q3")
        self.assertEqual(calls, ["q1", "q2"])
        self.assertEqual(r1["status"], "FOUND_NOT_VERIFIED")
        self.assertAlmostEqual(r1["budget"]["spent_usd"], 0.012, places=6)
        self.assertEqual(r2["status"], "SERVICE_UNAVAILABLE")
        self.assertAlmostEqual(r2["budget"]["spent_usd"], 0.019, places=6)
        self.assertEqual(r3["status"], "BUDGET_EXCEEDED")
        self.assertAlmostEqual(r3["budget"]["spent_usd"], 0.019, places=6)

    def test_http_402_out_of_credits_401_429_500_invalid_params_and_transport_errors(self):
        for code, expected in (
            (402, "OUT_OF_CREDITS"),
            (401, "AUTH_ERROR"),
            (403, "AUTH_ERROR"),
            (429, "RATE_LIMITED"),
            (500, "SERVICE_UNAVAILABLE"),
        ):
            with self.subTest(http_status=code):
                _, search, _ = _make_tools(
                    lambda *a, _c=code: HttpResponse(_c, {}, "error"),
                    max_budget=Decimal("0.05"),
                )
                with patch.dict(os.environ, {"EXA_API_KEY": "exa-key"}, clear=True):
                    res = search("test query")
                self.assertEqual(res["status"], expected)
                self.assertIs(res["verified"], False)

        # Invalid parameters make zero calls and spend nothing.
        calls = []
        _, search_p, guard = _make_tools(lambda *a: calls.append(a), max_budget=Decimal("0.05"))
        with patch.dict(os.environ, {"EXA_API_KEY": "exa-key"}, clear=True):
            self.assertEqual(search_p("q", num_results="0")["status"], "INVALID_PARAMETER")
            self.assertEqual(search_p("q", num_results="11")["status"], "INVALID_PARAMETER")
            self.assertEqual(search_p("q", search_type="deep")["status"], "INVALID_PARAMETER")
        self.assertEqual(calls, [])
        self.assertEqual(guard.summary()["spent_usd"], 0.0)

        # Transport errors (IncompleteRead, BadStatusLine, EOFError, zlib.error) never crash and redact key.
        secret = "exa-secret-broken-stream"
        for exc in (
            http.client.IncompleteRead(b"cut"),
            http.client.BadStatusLine(f"bad {secret}"),
            EOFError("eof"),
            zlib.error("bad zlib"),
        ):
            with self.subTest(exc=type(exc).__name__):
                def boom(*_args, _e=exc):
                    raise _e

                _, search_err, _ = _make_tools(boom, max_budget=Decimal("0.05"))
                with patch.dict(os.environ, {"EXA_API_KEY": secret}, clear=True):
                    res = search_err("query")
                self.assertEqual(res["status"], "SERVICE_UNAVAILABLE")
                self.assertIs(res["verified"], False)
                self.assertNotIn(secret, json.dumps(res))


class CitationMetadataAndPartyMatchingTests(unittest.TestCase):
    @staticmethod
    def _cl_ok(clusters, citation="347 U.S. 483"):
        payload = [
            {
                "citation": citation,
                "normalized_citations": [citation],
                "status": 200,
                "clusters": clusters,
            }
        ]
        return HttpResponse(200, {}, json.dumps(payload).encode("utf-8"))

    def test_online_year_and_court_checks_reject_mismatches_and_allow_valid_or_no_year(self):
        brown_cluster = {
            "case_name": "Brown v. Board of Education",
            "court": "Supreme Court of the United States",
            "date_filed": "1954-05-17",
            "absolute_url": "/opinion/105221/brown-v-board-of-education/",
        }

        # Wrong year (structured & free-text) and conflicting neutral/parenthetical year -> METADATA_MISMATCH
        for cit in (
            "347 U.S. 483 (2021)",
            "Brown v. Board, 347 U.S. 483 (2021)",
            "2021 OK CR 3 (1999)",
        ):
            with self.subTest(bad_year=cit):
                verify, _, _ = _make_tools(lambda *a, _c=cit: self._cl_ok([brown_cluster], citation=_c))
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify(cit)
                self.assertIs(res["verified"], False)
                self.assertEqual(res["status"], "METADATA_MISMATCH")
                self.assertEqual(res["fields"], ["year"])

        # Conflicting court in parenthetical vs reporter -> COURT_MISMATCH
        verify_cc, _, _ = _make_tools(
            lambda *a: self._cl_ok([brown_cluster], citation="347 U.S. 483 (Okla. Crim. App. 2021)")
        )
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_cc = verify_cc("347 U.S. 483 (Okla. Crim. App. 2021)")
        self.assertIs(res_cc["verified"], False)
        self.assertEqual(res_cc["status"], "COURT_MISMATCH")

        # Circuit reporter + wrong year/court against 1954 SCOTUS record -> rejected (verified: False)
        verify_f3d, _, _ = _make_tools(
            lambda *a: self._cl_ok([brown_cluster], citation="347 F.3d 483 (9th Cir. 2003)")
        )
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_f3d = verify_f3d("347 F.3d 483 (9th Cir. 2003)")
        self.assertIs(res_f3d["verified"], False)
        self.assertIn(res_f3d["status"], ("METADATA_MISMATCH", "COURT_MISMATCH"))

        # Circuit reporter with matching year but wrong court against SCOTUS record -> COURT_MISMATCH
        verify_f3d_court, _, _ = _make_tools(
            lambda *a: self._cl_ok([brown_cluster], citation="347 F.3d 483 (9th Cir. 1954)")
        )
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_f3d_court = verify_f3d_court("347 F.3d 483 (9th Cir. 1954)")
        self.assertIs(res_f3d_court["verified"], False)
        self.assertEqual(res_f3d_court["status"], "COURT_MISMATCH")

        # Valid matching year and court -> verified: True, year_checked: True
        verify_ok, _, _ = _make_tools(
            lambda *a: self._cl_ok([brown_cluster], citation="347 U.S. 483 (1954)")
        )
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_ok = verify_ok("347 U.S. 483 (1954)")
        self.assertEqual(res_ok["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(res_ok["verified"], True)
        self.assertIs(res_ok["year_checked"], True)
        self.assertIs(res_ok["court_checked"], True)

        # Spacing anomaly alone must NOT refuse when year/court match
        verify_sp, _, _ = _make_tools(
            lambda *a: self._cl_ok([brown_cluster], citation="347 U.S.483 (1954)")
        )
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_sp = verify_sp("347 U.S.483 (1954)")
        self.assertEqual(res_sp["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(res_sp["verified"], True)

        # No year in citation -> allowed with year_checked: False and note stating year not checked
        verify_ny, _, _ = _make_tools(lambda *a: self._cl_ok([brown_cluster], citation="347 U.S. 483"))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_ny = verify_ny("347 U.S. 483")
        self.assertEqual(res_ny["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(res_ny["verified"], True)
        self.assertIs(res_ny["year_checked"], False)
        self.assertIn("no year was read from the citation", res_ny["note"].lower())

        # No usable date_filed on record -> allowed with year_checked: False and note stating year not checked
        no_date_cluster = {
            "case_name": "Brown v. Board of Education",
            "court": "Supreme Court of the United States",
            "date_filed": "",
        }
        verify_nd, _, _ = _make_tools(lambda *a: self._cl_ok([no_date_cluster], citation="347 U.S. 483 (1954)"))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_nd = verify_nd("347 U.S. 483 (1954)")
        self.assertEqual(res_nd["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(res_nd["verified"], True)
        self.assertIs(res_nd["year_checked"], False)
        self.assertIn("year was not checked", res_nd["note"].lower())

    def test_oklahoma_courts_unknown_returned_court_unchecked_notes_and_neutral_freetext_year(self):
        # 1. Valid Oklahoma citations (full names and CourtListener court IDs) must verify.
        ok_accept = [
            ("500 P.2d 100 (Okla. 1972)", "Supreme Court of Oklahoma", "1972-01-01"),
            ("500 P.2d 100 (Okla. 1972)", "okla", "1972-01-01"),
            ("2021 OK 3", "okla", "2021-01-01"),
            ("2021 OK CR 3", "oklacrimapp", "2021-01-01"),
        ]
        for cit, cl_court, filed in ok_accept:
            with self.subTest(ok_accept=(cit, cl_court)):
                cluster = {"case_name": "State v. Doe", "court": cl_court, "date_filed": filed}
                verify, _, _ = _make_tools(lambda *a, _cl=cluster, _c=cit: self._cl_ok([_cl], citation=_c))
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify(cit)
                self.assertEqual(res["status"], "VERIFIED_COURTLISTENER")
                self.assertIs(res["verified"], True)
                self.assertIs(res["court_checked"], True)
                self.assertIs(res["year_checked"], True)

        # Same Oklahoma citations against the wrong Oklahoma court must refuse with COURT_MISMATCH.
        ok_reject = [
            ("500 P.2d 100 (Okla. 1972)", "Court of Criminal Appeals of Oklahoma", "1972-01-01"),
            ("500 P.2d 100 (Okla. 1972)", "oklacrimapp", "1972-01-01"),
            ("2021 OK 3", "oklacrimapp", "2021-01-01"),
            ("2021 OK 3", "oklacivapp", "2021-01-01"),
            ("2021 OK CR 3", "okla", "2021-01-01"),
            ("2021 OK CR 3", "oklacivapp", "2021-01-01"),
        ]
        for cit, cl_court, filed in ok_reject:
            with self.subTest(ok_reject=(cit, cl_court)):
                cluster = {"case_name": "State v. Doe", "court": cl_court, "date_filed": filed}
                verify, _, _ = _make_tools(lambda *a, _cl=cluster, _c=cit: self._cl_ok([_cl], citation=_c))
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify(cit)
                self.assertEqual(res["status"], "COURT_MISMATCH")
                self.assertIs(res["verified"], False)

        # Unmapped returned court name must NOT refuse; court_checked is False with explicit note.
        unmapped_cluster = {
            "case_name": "State v. Doe",
            "court": "Municipal Traffic Tribunal of Nowhere",
            "date_filed": "2021-01-01",
        }
        verify_unm, _, _ = _make_tools(lambda *a: self._cl_ok([unmapped_cluster], citation="2021 OK 3"))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_unm = verify_unm("2021 OK 3")
        self.assertEqual(res_unm["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(res_unm["verified"], True)
        self.assertIs(res_unm["court_checked"], False)
        self.assertIn("court was not checked", res_unm["note"].lower())

        # 2. Every VERIFIED_COURTLISTENER reply with court_checked False must explain court not checked.
        unchecked_court_cases = [
            (
                "Brown v. Board, 347 U.S. 483 (Okla. Crim. App. 1954)",
                {"case_name": "Brown v. Board of Education", "court": "Supreme Court of the United States", "date_filed": "1954-05-17"},
            ),
            (
                "500 P.2d 100 (Okl.Cr. 1972)",
                {"case_name": "State v. Doe", "court": "Court of Criminal Appeals of Oklahoma", "date_filed": "1972-01-01"},
            ),
            (
                "347 U.S. 483 (1954)",
                {"case_name": "Brown v. Board of Education", "date_filed": "1954-05-17"},
            ),
        ]
        for cit, cluster in unchecked_court_cases:
            with self.subTest(unchecked_court=cit):
                verify_uc, _, _ = _make_tools(lambda *a, _cl=cluster, _c=cit: self._cl_ok([_cl], citation=_c))
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res_uc = verify_uc(cit)
                self.assertEqual(res_uc["status"], "VERIFIED_COURTLISTENER")
                self.assertIs(res_uc["verified"], True)
                self.assertIs(res_uc["court_checked"], False)
                self.assertIn("court was not checked", res_uc["note"].lower())

        # 3. Free-text neutral citation ("2021 OK CIV APP 3") reads and checks its leading year.
        civ_ok = {"case_name": "Doe v. Roe", "court": "oklacivapp", "date_filed": "2021-05-01"}
        verify_civ_ok, _, _ = _make_tools(lambda *a: self._cl_ok([civ_ok], citation="2021 OK CIV APP 3"))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_civ_ok = verify_civ_ok("2021 OK CIV APP 3")
        self.assertEqual(res_civ_ok["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(res_civ_ok["verified"], True)
        self.assertIs(res_civ_ok["year_checked"], True)
        self.assertNotIn("no year was", res_civ_ok["note"].lower())

        civ_bad = {"case_name": "Doe v. Roe", "court": "oklacivapp", "date_filed": "2019-05-01"}
        verify_civ_bad, _, _ = _make_tools(lambda *a: self._cl_ok([civ_bad], citation="2021 OK CIV APP 3"))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_civ_bad = verify_civ_bad("2021 OK CIV APP 3")
        self.assertEqual(res_civ_bad["status"], "METADATA_MISMATCH")
        self.assertIs(res_civ_bad["verified"], False)
        self.assertEqual(res_civ_bad["fields"], ["year"])

    def test_two_digit_neutral_year_and_docket_parentheticals(self):
        # 1. "21 OK CR 3" carries expected_four_digit_year -> treat year as not read (year_checked=False).
        okcr_cluster = {
            "case_name": "State v. Doe",
            "court": "oklacrimapp",
            "date_filed": "2021-03-01",
        }
        verify_2d, _, _ = _make_tools(lambda *a: self._cl_ok([okcr_cluster], citation="21 OK CR 3"))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_2d = verify_2d("21 OK CR 3")
        self.assertEqual(res_2d["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(res_2d["verified"], True)
        self.assertIs(res_2d["year_checked"], False)
        self.assertIn("no year was read from the citation", res_2d["note"].lower())
        self.assertNotIn("(21)", res_2d["note"])

        # 2. Docket numbers in parentheses are NOT treated as years; real dates still are.
        brown_cluster = {
            "case_name": "Brown v. Board of Education",
            "court": "Supreme Court of the United States",
            "date_filed": "1954-05-17",
        }
        # Free-text with docket parenthetical + real year parenthetical must verify with year_checked=True.
        verify_both, _, _ = _make_tools(
            lambda *a: self._cl_ok([brown_cluster], citation="347 U.S. 483 (No. 2019) (1954)")
        )
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_both = verify_both("347 U.S. 483 (No. 2019) (1954)")
        self.assertEqual(res_both["status"], "VERIFIED_COURTLISTENER")
        self.assertIs(res_both["verified"], True)
        self.assertIs(res_both["year_checked"], True)

        # Free-text with only a docket parenthetical (No., Nos., #, Docket) -> year_checked=False.
        for docket_cit in (
            "Brown v. Board, 347 U.S. 483 (No. 2019)",
            "Brown v. Board, 347 U.S. 483 (Nos. 2019)",
            "Brown v. Board, 347 U.S. 483 (# 2019)",
            "Brown v. Board, 347 U.S. 483 (#2019)",
            "Brown v. Board, 347 U.S. 483 (Docket 2019)",
            "Brown v. Board, 347 U.S. 483 (Docket No. 2019)",
        ):
            with self.subTest(docket_cit=docket_cit):
                verify_dk, _, _ = _make_tools(
                    lambda *a, _c=docket_cit: self._cl_ok([brown_cluster], citation=_c)
                )
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res_dk = verify_dk(docket_cit)
                self.assertEqual(res_dk["status"], "VERIFIED_COURTLISTENER")
                self.assertIs(res_dk["verified"], True)
                self.assertIs(res_dk["year_checked"], False)
                self.assertIn("no year was read from the citation", res_dk["note"].lower())

        # Real date parentheticals in free-text form must still be read and checked.
        for dated_cit, filed_year in (
            ("Brown v. Board, 347 U.S. 483 (1954)", "1954-05-17"),
            ("Brown v. Board, 347 U.S. 483 (May 17, 1954)", "1954-05-17"),
            ("State v. Doe, 500 P.2d 100 (Okla. Crim. App. 1972)", "1972-06-01"),
        ):
            with self.subTest(dated_cit=dated_cit):
                cl = {"case_name": "Case", "court": "Supreme Court of the United States", "date_filed": filed_year}
                verify_dt, _, _ = _make_tools(lambda *a, _cl=cl, _c=dated_cit: self._cl_ok([_cl], citation=_c))
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res_dt = verify_dt(dated_cit)
                self.assertEqual(res_dt["status"], "VERIFIED_COURTLISTENER")
                self.assertIs(res_dt["verified"], True)
                self.assertIs(res_dt["year_checked"], True)

                wrong_cl = {"case_name": "Case", "court": "Supreme Court of the United States", "date_filed": "1999-01-01"}
                verify_wrong, _, _ = _make_tools(
                    lambda *a, _cl=wrong_cl, _c=dated_cit: self._cl_ok([_cl], citation=_c)
                )
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res_wrong = verify_wrong(dated_cit)
                self.assertEqual(res_wrong["status"], "METADATA_MISMATCH")
                self.assertIs(res_wrong["verified"], False)
                self.assertEqual(res_wrong["fields"], ["year"])

    def test_directional_party_matching_and_ex_parte_filler(self):
        reject_cases = [
            ("410 U.S. 113", "Roe v. Wade Memorial Hospital", "Roe v. Wade"),
            ("418 U.S. 683", "United States v. Nixon Enterprises", "United States v. Nixon"),
            ("347 U.S. 483", "Smith v. Allen Pharmaceuticals, Inc.", "Smith v. Allen"),
            ("317 U.S. 1", "Ex parte A", "Ex parte Quirin"),
            ("576 U.S. 644", "James Obergefell v. Richard Hodges", "Obergefell v. Hodges"),
        ]
        for cit, supplied, real_name in reject_cases:
            with self.subTest(supplied=supplied, real_name=real_name):
                cluster = {"case_name": real_name, "date_filed": "2015-06-26"}
                verify, _, _ = _make_tools(lambda *a, _cl=cluster, _c=cit: self._cl_ok([_cl], citation=_c))
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify(cit, case_name=supplied)
                self.assertEqual(res["status"], "CASE_NAME_MISMATCH")
                self.assertIs(res["verified"], False)
                self.assertIn(real_name, res["note"])

        # Supplied extra words are surfaced in the note so a reader can compare.
        cluster_ob = {"case_name": "Obergefell v. Hodges", "date_filed": "2015-06-26"}
        verify_ob, _, _ = _make_tools(lambda *a: self._cl_ok([cluster_ob], citation="576 U.S. 644"))
        with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
            res_ob = verify_ob("576 U.S. 644", case_name="James Obergefell v. Hodges")
        self.assertEqual(res_ob["status"], "CASE_NAME_MISMATCH")
        self.assertIn("james", res_ob["note"])
        self.assertIn("Obergefell v. Hodges", res_ob["note"])

        # Valid shorter supplied names still match fuller record captions.
        accept_cases = [
            ("576 U.S. 644", "Obergefell v. Hodges", "James Obergefell v. Richard Hodges"),
            ("387 U.S. 1", "In re Gault", "In the Matter of Paul L. Gault"),
            ("387 U.S. 1", "In re Gault", "In re Gault"),
        ]
        for cit, supplied, real_name in accept_cases:
            with self.subTest(accept=supplied, real_name=real_name):
                cluster = {"case_name": real_name, "date_filed": "1967-05-15"}
                verify, _, _ = _make_tools(lambda *a, _cl=cluster, _c=cit: self._cl_ok([_cl], citation=_c))
                with patch.dict(os.environ, {"COURTLISTENER_API_TOKEN": "cl-tok"}, clear=True):
                    res = verify(cit, case_name=supplied)
                self.assertEqual(res["status"], "VERIFIED_COURTLISTENER")
                self.assertIs(res["verified"], True)


if __name__ == "__main__":
    unittest.main()
