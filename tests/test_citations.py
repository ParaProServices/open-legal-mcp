import json
import unittest
from importlib.resources import files
from unittest.mock import patch

import citation_check_mcp as citations
from citation_check_mcp import parse_legal_citation as parse
from citation_check_mcp import verify_citation_against_catalog as verify


class ParserTests(unittest.TestCase):
    def test_reporter_formats(self):
        for text, volume, reporter, page, court, year in (
            (
                "515 U.S. 450 (1995)",
                515,
                "U.S.",
                450,
                "Supreme Court of the United States",
                1995,
            ),
            ("958 F.2d 332 (10th Cir. 1992)", 958, "F.2d", 332, "10th Cir.", 1992),
            ("722 F.3d 1216 (10th Cir. 2013)", 722, "F.3d", 1216, "10th Cir.", 2013),
            ("108 F.4th 1226 (10th Cir. 2024)", 108, "F.4th", 1226, "10th Cir.", 2024),
            ("282 P.2d 258", 282, "P.2d", 258, None, None),
            ("511 P.3d 1052", 511, "P.3d", 1052, None, None),
            ("2024 OK 68", 2024, "OK", 68, "Oklahoma Supreme Court", 2024),
            (
                "1955 OK CR 46",
                1955,
                "OK CR",
                46,
                "Oklahoma Court of Criminal Appeals",
                1955,
            ),
        ):
            with self.subTest(text=text):
                parsed = parse(text)
                self.assertEqual(parsed["status"], "PARSED")
                self.assertEqual(parsed["anomalies"], [])
                self.assertEqual(
                    tuple(
                        parsed[k]
                        for k in ("volume", "reporter", "page", "court", "year")
                    ),
                    (volume, reporter, page, court, year),
                )
                self.assertNotIn("verified", parsed)
                if reporter.startswith("OK"):
                    self.assertEqual(parsed["decision_number"], page)

    def test_statute_sections_are_not_pages(self):
        for section in ("332.2(B)", "332.2(F)", "332.7"):
            parsed = parse(f"57 O.S. § {section}")
            self.assertEqual(parsed["kind"], "statute")
            self.assertEqual(parsed["reporter"], "O.S.")
            self.assertEqual(parsed["section"], section)
            self.assertEqual(parsed["title"], 57)
            self.assertIsNone(parsed["page"])
            self.assertIsNone(parsed["court"])
            self.assertEqual(parsed["anomalies"], [])

    def test_format_anomalies(self):
        for text, flag in (
            ("515 US 450 (1995)", "noncanonical_reporter"),
            ("722 F3d 1216", "noncanonical_reporter"),
            ("1955 OKCR 46", "noncanonical_reporter"),
            ("515U.S.450", "missing_reporter_spacing"),
            ("57 O.S. 332.7", "missing_section_symbol"),
            ("2024 OK 68 (1995)", "conflicting_year"),
            ("515 U.S. 450 (10th Cir. 1995)", "conflicting_court"),
        ):
            with self.subTest(text=text):
                self.assertIn(flag, parse(text)["anomalies"])

    def test_full_match_required(self):
        for text in (
            "",
            "unsupported",
            "prefix 515 U.S. 450 (1995)",
            "2024 OK 68 trailing",
            "515 U.S. 450 (1995), 498 U.S. 505 (1991)",
            "F.4th",
        ):
            self.assertEqual(parse(text)["status"], "ABSTAIN_UNRECOGNIZED_FORMAT")
            self.assertFalse(verify(text)["verified"])


class CatalogTests(unittest.TestCase):
    def test_all_records_and_provenance(self):
        catalog = json.loads(files(citations).joinpath("catalog.json").read_bytes())
        self.assertEqual(len(catalog), 3)
        for text, record in zip(
            ("515 U.S. 450 (1995)", "498 U.S. 505 (1991)", "2024 OK 68"), catalog
        ):
            result = verify(text, case_name=record["case_name"], court=record["court"])
            self.assertEqual(
                result, {"status": "VERIFIED_EXACT", "verified": True, "record": record}
            )
            self.assertRegex(
                record["source_url"], r"^https://(tile\.loc\.gov|www\.oscn\.net)/"
            )

    def test_metadata_conflicts_never_verify(self):
        for text, kwargs, field in (
            ("515 U.S. 450 (1991)", {}, "year"),
            ("2024 OK 68 (1995)", {}, "year"),
            ("515 U.S. 450 (10th Cir. 1995)", {}, "court"),
            ("2024 OK 68", {"court": "Oklahoma Court of Criminal Appeals"}, "court"),
            ("515 U.S. 450 (1995)", {"case_name": "Deliberate mismatch"}, "case_name"),
        ):
            with self.subTest(text=text, field=field):
                self.assertEqual(
                    verify(text, **kwargs),
                    {
                        "status": "METADATA_MISMATCH",
                        "verified": False,
                        "fields": [field],
                    },
                )

    def test_unknown_locator_and_statute(self):
        expected = {
            "status": "ABSTAIN_NOT_IN_LOCAL_CATALOG",
            "verified": False,
            "catalog_size": 3,
            "meaning": "not in bundled 3-record catalog; existence not assessed",
        }
        for text in ("1955 OK CR 46", "511 P.3d 1052", "57 O.S. § 332.7", "2022 OK 47"):
            self.assertEqual(verify(text), expected)
        self.assertIn("3-record catalog", citations.TOOLS[1].description)

    def test_no_silent_repair(self):
        for text in ("515 U.S. 450", "515 US 450 (1995)", "515U.S.450 (1995)"):
            self.assertEqual(
                verify(text),
                {"status": "ABSTAIN_INCOMPLETE_OR_NONCANONICAL", "verified": False},
            )

    def test_missing_catalog_abstains(self):
        with patch.object(citations, "files", side_effect=FileNotFoundError):
            self.assertEqual(
                verify("2024 OK 68"),
                {"status": "ABSTAIN_CATALOG_UNAVAILABLE", "verified": False},
            )

    def test_catalog_integrity(self):
        with patch.object(citations, "CATALOG_SHA256", ""):
            self.assertEqual(
                verify("2024 OK 68"),
                {"status": "ABSTAIN_CATALOG_MISMATCH", "verified": False},
            )

    def test_citation_parser_edge_cases_and_zero_hallucination(self):
        self.assertIn("missing_parenthetical_spacing", parse("515 U.S. 450(1995)")["anomalies"])
        self.assertEqual(
            verify("515 U.S. 450(1995)"),
            {"status": "ABSTAIN_INCOMPLETE_OR_NONCANONICAL", "verified": False},
        )
        for bad_year in (
            "515 U.S. 450 (9999)",
            "515 U.S. 450 (1000)",
            "9999 OK 1",
            "57 O.S. 9999 § 332.2",
        ):
            with self.subTest(bad_year=bad_year):
                self.assertIn("implausible_year", parse(bad_year)["anomalies"])
        for cross in ("958 F.2d 332 (Okla. 1992)", "511 P.3d 1052 (10th Cir. 2022)"):
            with self.subTest(cross=cross):
                parsed = parse(cross)
                self.assertIn("conflicting_court", parsed["anomalies"])
                self.assertIsNone(parsed["court"])
        for zero_sec in ("57 O.S. § 0", "57 O.S. § 00"):
            with self.subTest(zero_sec=zero_sec):
                self.assertEqual(parse(zero_sec)["status"], "ABSTAIN_UNRECOGNIZED_FORMAT")
        civ = parse("245 P.3d 100 (Okla. Civ. App. 2010)")
        self.assertEqual(civ["status"], "PARSED")
        self.assertEqual(civ["court"], "Okla. Civ. App.")
        self.assertEqual(civ["anomalies"], [])
        expected_absent = {
            "status": "ABSTAIN_NOT_IN_LOCAL_CATALOG",
            "verified": False,
            "catalog_size": 3,
            "meaning": "not in bundled 3-record catalog; existence not assessed",
        }
        for hallucinated in (
            "999 U.S. 999 (2024)",
            "515 U.S. 451 (1995)",
            "410 U.S. 113 (1973)",
            "2024 OK CR 1",
            "57 O.S. § 332.2",
            "Smith v. Jones, 515 U.S. 450 (1995)",
            "515 U.S. 450, 455 (1995)",
        ):
            with self.subTest(hallucinated=hallucinated):
                self.assertEqual(verify(hallucinated), expected_absent)
