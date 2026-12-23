"""Structural citation parsing and closed-catalog comparisons."""

import hashlib
import json
import re
import sys
from importlib.resources import files

from legal_stdio import VERSION, Object, Session, Tool, run_cli, serve

NOTICE = (
    "Citation format and local metadata only, not legal advice. "
    "Clemency and public-records coverage is Oklahoma only. "
    "No holding, legal effect or current validity is verified. Omit personal details."
)
CATALOG_SHA256 = "7162d6729e6096e0771411ff8de75d501bb1f01407551795ba4cec7b167bfceb"
REPORTERS = {
    "us": "U.S.",
    "f2d": "F.2d",
    "f3d": "F.3d",
    "f4th": "F.4th",
    "p2d": "P.2d",
    "p3d": "P.3d",
    "ok": "OK",
    "okcr": "OK CR",
    "os": "O.S.",
}
COURTS = {
    "U.S.": "Supreme Court of the United States",
    "OK": "Oklahoma Supreme Court",
    "OK CR": "Oklahoma Court of Criminal Appeals",
}
CASE = re.compile(
    r"(?P<volume>[1-9][0-9]{0,3}) *(?P<reporter>U\.? *S\.?|F\.? *(?:2d|3d|4th)|"
    r"P\.? *(?:2d|3d)|OK(?: *CR)?) *(?P<page>[1-9][0-9]{0,5})"
    r"(?: *\((?:(?P<court>[a-z0-9. ]{1,64}) +)?(?P<year>[1-9][0-9]{3})\))?",
    re.I | re.ASCII,
)
STATUTE = re.compile(
    r"(?P<volume>[1-9][0-9]{0,2}) *(?P<reporter>O\.? *S\.?) *"
    r"(?:(?P<year>[1-9][0-9]{3}) *(?=§))?(?P<symbol>§)? *"
    r"(?P<section>[1-9][0-9]*(?:[.-][0-9]+)*(?:\([A-Za-z0-9]{1,4}\))*)",
    re.I | re.ASCII,
)
CIRCUIT = re.compile(r"(?:(?:1st|2d|2nd|3d|3rd|[4-9]th|10th|11th|D\.C\.|Fed\.) Cir\.)")


def parse_legal_citation(citation: str) -> Object:
    text = " ".join(citation.split())
    statute = STATUTE.fullmatch(text)
    match = statute or CASE.fullmatch(text)
    if not match:
        return {
            "status": "ABSTAIN_UNRECOGNIZED_FORMAT",
            "anomalies": ["unsupported_format"],
        }

    fields = match.groupdict()
    raw = fields["reporter"]
    reporter = REPORTERS[re.sub(r"[. ]", "", raw).lower()]
    volume = int(fields["volume"])
    year = int(fields["year"]) if fields["year"] else None
    anomalies = []
    if raw != reporter:
        anomalies.append("noncanonical_reporter")
    if (
        not text[match.start("reporter") - 1].isspace()
        or not text[match.end("reporter")].isspace()
    ):
        anomalies.append("missing_reporter_spacing")

    parsed: Object = {
        "status": "PARSED",
        "volume": volume,
        "reporter": reporter,
        "page": None,
        "court": COURTS.get(reporter),
        "year": year,
        "anomalies": anomalies,
    }
    if statute:
        if not fields["symbol"]:
            anomalies.append("missing_section_symbol")
        if year is not None and not (1890 <= year <= 2100):
            anomalies.append("implausible_year")
        return {
            **parsed,
            "kind": "statute",
            "title": volume,
            "section": fields["section"],
        }

    page = int(fields["page"])
    parsed.update(kind="case", page=page)
    if match.group("year") is not None and not text[match.end("page")].isspace():
        anomalies.append("missing_parenthetical_spacing")
    if reporter in {"OK", "OK CR"}:
        if volume < 1000:
            anomalies.append("expected_four_digit_year")
        elif not (1890 <= volume <= 2100):
            anomalies.append("implausible_year")
        if year is not None and year != volume:
            anomalies.append("conflicting_year")
        parsed.update(year=volume, decision_number=page)
    elif year is not None and not (1750 <= year <= 2100):
        anomalies.append("implausible_year")
    court = fields["court"]
    if court:
        # Do not reflect arbitrary parenthetical text into a response.
        if reporter in COURTS:
            if court != COURTS[reporter]:
                anomalies.append("conflicting_court")
        elif reporter in {"F.2d", "F.3d", "F.4th"}:
            if CIRCUIT.fullmatch(court):
                parsed["court"] = court
            elif court in {"Okla.", "Okla. Crim. App.", "Okla. Civ. App."}:
                anomalies.append("conflicting_court")
            else:
                anomalies.append("unrecognized_court")
        elif reporter in {"P.2d", "P.3d"}:
            if court in {"Okla.", "Okla. Crim. App.", "Okla. Civ. App."}:
                parsed["court"] = court
            elif CIRCUIT.fullmatch(court):
                anomalies.append("conflicting_court")
            else:
                anomalies.append("unrecognized_court")
        else:
            anomalies.append("unrecognized_court")
    return parsed


CATALOG_SIZE = 3


def verify_citation_against_catalog(
    citation: str, case_name: str | None = None, court: str | None = None
) -> Object:
    parsed = parse_legal_citation(citation)
    absent = {
        "status": "ABSTAIN_NOT_IN_LOCAL_CATALOG",
        "verified": False,
        "catalog_size": CATALOG_SIZE,
        "meaning": "not in bundled 3-record catalog; existence not assessed",
    }
    if parsed.get("kind") != "case":
        return absent

    try:
        raw = files(__package__).joinpath("catalog.json").read_bytes()
    except OSError:
        return {"status": "ABSTAIN_CATALOG_UNAVAILABLE", "verified": False}
    if hashlib.sha256(raw).hexdigest() != CATALOG_SHA256:
        return {"status": "ABSTAIN_CATALOG_MISMATCH", "verified": False}

    for record in json.loads(raw):
        if any(parsed[k] != record[k] for k in ("volume", "reporter", "page")):
            continue
        conflicts = []
        flags = parsed["anomalies"]
        if "conflicting_year" in flags or parsed["year"] not in (None, record["year"]):
            conflicts.append("year")
        if "conflicting_court" in flags or (court and court.strip() != record["court"]):
            conflicts.append("court")
        if case_name and case_name.strip() != record["case_name"]:
            conflicts.append("case_name")
        if conflicts:
            return {
                "status": "METADATA_MISMATCH",
                "verified": False,
                "fields": conflicts,
            }
        if flags or parsed["year"] is None:
            return {"status": "ABSTAIN_INCOMPLETE_OR_NONCANONICAL", "verified": False}
        return {"status": "VERIFIED_EXACT", "verified": True, "record": record}
    return absent


TOOLS = [
    Tool(
        parse_legal_citation,
        "Parse one reporter or Oklahoma statute citation without a case name. No verification.",
        ("citation",),
    ),
    Tool(
        verify_citation_against_catalog,
        "Compare a single citation (including year) against the bundled 3-record catalog. "
        "verified=false with ABSTAIN_NOT_IN_LOCAL_CATALOG means not in bundled 3-record catalog; "
        "existence not assessed. Optional case_name and court must match exactly.",
        ("citation",),
        ("case_name", "court"),
    ),
]


def check_catalog() -> tuple[bool, str]:
    try:
        raw = files(__package__).joinpath("catalog.json").read_bytes()
    except OSError:
        return False, "catalog unreadable"
    if hashlib.sha256(raw).hexdigest() != CATALOG_SHA256:
        return False, "catalog sha256 mismatch"
    return True, f"catalog.json ({CATALOG_SIZE} records) sha256 verified"


def _usage(stream=None) -> None:
    print(
        f"Usage: {__name__} [--check | --version | --help] "
        "[--online [--max-budget-usd <USD>]]",
        file=stream,
    )


def _parse_cli_args(argv: list[str]) -> tuple[bool, bool, str | None]:
    """Parse opt-in --online flags for citation_check_mcp without importing _online."""
    online = False
    check = False
    budget_raw: str | None = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--online":
            online = True
        elif arg == "--check":
            check = True
        elif arg == "--max-budget-usd":
            if i + 1 >= len(argv):
                raise ValueError("--max-budget-usd requires a value")
            budget_raw = argv[i + 1]
            i += 1
        elif arg.startswith("--max-budget-usd="):
            budget_raw = arg.split("=", 1)[1]
        else:
            raise ValueError(f"Unknown option: {arg}")
        i += 1
    if budget_raw is not None and not online:
        raise ValueError("--max-budget-usd requires --online")
    return online, check, budget_raw


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else list(argv)
    if args in (["-h"], ["--help"]):
        _usage()
        print(
            "Runs the offline read-only MCP server over stdio by default. "
            "Pass --online to enable opt-in CourtListener verification and "
            "Exa web search (pass --max-budget-usd <USD> for Exa; per-process cap resets on restart)."
        )
        return
    if not args or args in (["--version"], ["--check"]):
        run_cli(Session(__name__, NOTICE, TOOLS), check_catalog, args)
        return

    try:
        online, check, budget_raw = _parse_cli_args(args)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        _usage(sys.stderr)
        raise SystemExit(2)

    if not online:
        _usage(sys.stderr)
        raise SystemExit(2)

    # Lazy import only when explicitly opted into --online.
    from citation_check_mcp import _online

    max_budget = None
    if budget_raw is not None:
        try:
            max_budget = _online.parse_budget_usd(budget_raw)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            _usage(sys.stderr)
            raise SystemExit(2)

    online_tools, _guard = _online.build_online_tools(max_budget_usd=max_budget)
    session = Session(__name__, _online.ONLINE_NOTICE, [*TOOLS, *online_tools])
    if check:
        ok, detail = check_catalog()
        tool_names = ", ".join(session.tools)
        online_detail = _online.format_online_check(max_budget)
        print(
            f"{session.name} {VERSION} | tools: {tool_names} | "
            f"data: {'OK' if ok else 'FAIL'} ({detail}) | {online_detail}"
        )
        if not ok:
            raise SystemExit(1)
        return
    if sys.stdin.isatty():
        print(
            "MCP stdio server (online mode); waiting for a client. "
            "Run with --check --online to verify readiness without network calls.",
            file=sys.stderr,
        )
    serve(session)
