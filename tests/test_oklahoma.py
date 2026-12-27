import hashlib
import json
import unittest
from importlib.resources import files
from unittest.mock import patch
from urllib.parse import urlsplit

import ok_clemency_ora_mcp as ok


class OklahomaTests(unittest.TestCase):
    def test_authorities_and_verbatim_excerpts(self):
        info = ok.ok_commutation_process_overview()
        expected = [
            (
                "Okla. Const. art. VI, § 10",
                "oc6.rtf",
                "after favorable recommendation by a majority vote of the Pardon and Parole Board",
            ),
            (
                "57 O.S. § 332.2",
                "os57.pdf#page=79",
                "only after application is made to the Pardon and Parole Board",
            ),
            (
                "57 O.S. § 332.2",
                "os57.pdf#page=80",
                "an accelerated, single-stage commutation docket",
            ),
            ("57 O.S. § 332.7", "os57.pdf#page=85", "Consideration for parole."),
        ]
        self.assertEqual(info["status"], "OK")
        self.assertEqual(info["as_of"], ok.AS_OF)
        self.assertEqual(info["jurisdiction"], "Oklahoma")
        self.assertEqual(len(info["authorities"]), len(expected))
        for link, (citation, end, excerpt) in zip(info["authorities"], expected):
            self.assertEqual(link["citation"], citation)
            self.assertEqual(link["excerpt"], excerpt)
            self.assertTrue(link["url"].startswith("https://www.oklegislature.gov/"))
            self.assertTrue(link["url"].endswith(end))

    def test_distinct_processes(self):
        overview = ok.ok_commutation_process_overview()
        for name, effect, decision in (
            ("commutation", "Reduces", "Governor"),
            ("pardon", "record", "hearing"),
            ("parole", "supervised", "nonviolent"),
        ):
            item = overview[name]
            self.assertIn(effect, item["effect"])
            self.assertIn(decision, item["decision"])
            self.assertTrue(item["url"].startswith("https://oklahoma.gov/ppb/"))
            self.assertIn("Okla. Const. art. VI, § 10", item["citations"])
        self.assertIn("single-stage", overview["commutation"]["process"][-1])

    def test_registry_snapshot_and_filter(self):
        result = ok.ok_ora_source_registry()
        raw = files(ok).joinpath("ok_primary_sources.json").read_bytes()
        digest = "9fc973c15e4307a686e6db0412ee86b2f200e5abe7c619966e41d06ff250a062"
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["provenance"]["sha256"], digest)
        self.assertEqual(result["provenance"]["as_of"], ok.AS_OF)
        rows = result["sources"]
        self.assertEqual(
            rows, [r for r in json.loads(raw) if r["scope"] in {"main", "pdf"}]
        )
        self.assertEqual(len(rows), 7)
        self.assertEqual(len({r["id"] for r in rows}), 7)
        for row in rows:
            url = urlsplit(row["url"])
            self.assertEqual(url.scheme, "https")
            self.assertIn(url.netloc, {"oklahoma.gov", "www.oscn.net"})

    def test_registry_fails_closed(self):
        with patch.object(ok, "DIGEST", ""):
            self.assertEqual(
                ok.ok_ora_source_registry(),
                {"status": "ABSTAIN_SNAPSHOT_MISMATCH", "sources": []},
            )

    def test_missing_snapshot_abstains(self):
        with patch.object(ok, "files", side_effect=FileNotFoundError):
            self.assertEqual(
                ok.ok_ora_source_registry(),
                {"status": "ABSTAIN_SNAPSHOT_UNAVAILABLE", "sources": []},
            )

    def test_scope_explicit(self):
        for query in (
            "Pardon in Oklahoma?",
            "PAROLE IN OKLAHOMA",
            "OK parole",
            "Okla. clemency",
            "oklahoma pardon or parole",
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    ok.ok_clemency_scope_check(query),
                    {
                        "status": "IN_SCOPE_OKLAHOMA",
                        "in_scope": True,
                        "matched_markers": ["OKLAHOMA"],
                    },
                )

    def test_other_jurisdictions_take_precedence(self):
        for place in (
            "Texas",
            "New York",
            "West Virginia",
            "south-dakota",
            "federal",
            "another state",
            "tx",
            "DC",
            *sorted(ok.OTHER_CODES),
        ):
            with self.subTest(place=place):
                answer = ok.ok_clemency_scope_check(f"Oklahoma and {place} parole?")
                self.assertEqual(answer["status"], "OUT_OF_SCOPE_NON_OKLAHOMA")
                self.assertIs(answer["in_scope"], False)
                self.assertTrue(answer["matched_markers"])

    def test_unclear_scope_abstains(self):
        for query in (
            "parole",
            "ok, explain this",
            "OK, how do I get a pardon?",
            "Tokyo",
            "Oklahomax",
            "Tell me about parole",
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    ok.ok_clemency_scope_check(query),
                    {
                        "status": "ABSTAIN_UNCLEAR_JURISDICTION",
                        "in_scope": False,
                        "matched_markers": [],
                    },
                )

    def test_scope_exclusion_territories_dotted_and_allcaps(self):
        for query in (
            "non-Oklahoma clemency",
            "outside Oklahoma parole",
            "outside of Oklahoma commutation",
            "out-of-state pardon in Oklahoma",
            "Oklahoma and Guam pardon",
            "Oklahoma and Virgin Islands pardon",
            "Oklahoma and American Samoa pardon",
            "Oklahoma and Northern Mariana Islands pardon",
            "Oklahoma presidential pardon",
            "Oklahoma and U.S. pardon",
            "Oklahoma and BOP records",
            "Oklahoma tribal court conviction pardon",
            "Oklahoma military court-martial pardon",
            "Oklahoma and D.C. parole",
            "Oklahoma and N.Y. parole",
            "Oklahoma and N.C. parole",
            "Oklahoma and W.Va. parole",
            "Oklahoma and Calif. parole",
            "Okla. and Tex. parole",
            "Oklahoma and Mass. parole",
            "OKLAHOMA AND TX PAROLE",
            "OKLAHOMA AND TEXAS PAROLE",
        ):
            with self.subTest(out_of_scope=query):
                answer = ok.ok_clemency_scope_check(query)
                self.assertEqual(answer["status"], "OUT_OF_SCOPE_NON_OKLAHOMA")
                self.assertIs(answer["in_scope"], False)
                self.assertTrue(answer["matched_markers"])

        for query in (
            "OKLAHOMA PARDON OR PAROLE",
            "PARDON OR PAROLE IN OKLAHOMA",
            "HELP ME WITH OKLAHOMA PAROLE",
            "HOW DOES PAROLE WORK IN THE STATE OF OKLAHOMA",
            "CLEMENCY AS AN OPTION IN OKLAHOMA",
            "Oklahoma 2nd stage commutation review",
            "Oklahoma Ct. of Criminal Appeals parole",
            "Oklahoma mass incarceration pardon",
            "Oklahoma ill inmate parole",
            "Oklahoma miss deadline",
            "In Oklahoma, how does parole work?",
        ):
            with self.subTest(in_scope=query):
                self.assertEqual(
                    ok.ok_clemency_scope_check(query),
                    {
                        "status": "IN_SCOPE_OKLAHOMA",
                        "in_scope": True,
                        "matched_markers": ["OKLAHOMA"],
                    },
                )

    def test_conversational_ok_abstains_and_dotted_title_state_abbrevs_out_of_scope(self):
        for query in (
            "OK. How do I get a pardon in my state?",
            "OK so how do I apply for a commutation?",
            "OK how does parole work?",
            "OK what is clemency?",
            "OK then explain pardon",
        ):
            with self.subTest(abstain=query):
                self.assertEqual(
                    ok.ok_clemency_scope_check(query),
                    {
                        "status": "ABSTAIN_UNCLEAR_JURISDICTION",
                        "in_scope": False,
                        "matched_markers": [],
                    },
                )

        for query in (
            "Pa. pardon in OK",
            "Va. clemency in Oklahoma",
            "Ga. parole in OK",
            "La. commutation in Oklahoma",
            "Md. pardon in OK",
            "Mo. parole in OK",
            "Ky. clemency in OK",
            "Vt. pardon in OK",
        ):
            with self.subTest(out_of_scope=query):
                res = ok.ok_clemency_scope_check(query)
                self.assertEqual(res["status"], "OUT_OF_SCOPE_NON_OKLAHOMA")
                self.assertIs(res["in_scope"], False)
                self.assertTrue(res["matched_markers"])

        for query in (
            "OK parole",
            "OK commutation process",
            "Commutation in Tulsa, OK",
            "Commutation (OK)",
            "Oklahoma Ct. of Criminal Appeals parole",
        ):
            with self.subTest(keep_in_scope=query):
                self.assertEqual(
                    ok.ok_clemency_scope_check(query),
                    {
                        "status": "IN_SCOPE_OKLAHOMA",
                        "in_scope": True,
                        "matched_markers": ["OKLAHOMA"],
                    },
                )
