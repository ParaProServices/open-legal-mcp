"""Oklahoma public information only. No searches or filings."""

import hashlib
import json
import re
from importlib.resources import files
from urllib.parse import urlsplit

from legal_stdio import Object, Session, Tool, run_cli

AS_OF = "2026-12-12"
NOTICE = (
    "Oklahoma only. General public information, not legal advice. "
    "No individual eligibility assessment or assurance of relief. "
    "Statute text and links reflect a snapshot and may be out of date; confirm against the linked source. "
    "Do not supply personal information."
)
SNAPSHOT = "ok_primary_sources.json"
DIGEST = "9fc973c15e4307a686e6db0412ee86b2f200e5abe7c619966e41d06ff250a062"
CONSTITUTION = "Okla. Const. art. VI, § 10"
APPLICATION = "57 O.S. § 332.2"
PAROLE = "57 O.S. § 332.7"
TITLE_57 = "https://www.oklegislature.gov/OK_Statutes/CompleteTitles/os57.pdf"
BOARD = "https://oklahoma.gov/ppb/"


def ok_commutation_process_overview() -> Object:
    return {
        "status": "OK",
        "as_of": AS_OF,
        "jurisdiction": "Oklahoma",
        "authorities": [
            {
                "citation": CONSTITUTION,
                "url": "https://www.oklegislature.gov/OKStatutes/CompleteTitles/oc6.rtf",
                "excerpt": "after favorable recommendation by a majority vote of the Pardon and Parole Board",
            },
            {
                "citation": APPLICATION,
                "pinpoint": "(B)",
                "url": TITLE_57 + "#page=79",
                "excerpt": "only after application is made to the Pardon and Parole Board",
            },
            {
                "citation": APPLICATION,
                "pinpoint": "(F)",
                "url": TITLE_57 + "#page=80",
                "excerpt": "an accelerated, single-stage commutation docket",
            },
            {
                "citation": PAROLE,
                "pinpoint": "(A)–(C)",
                "url": TITLE_57 + "#page=85",
                "excerpt": "Consideration for parole.",
            },
        ],
        "commutation": {
            "effect": "Reduces the punishment. Release is not assured.",
            "decision": "The Governor may grant relief after conviction and a favorable Board majority recommendation.",
            "process": [
                "An application to the Pardon and Parole Board is required.",
                "In the usual two-stage process the Board first reviews the file, then decides whether to recommend relief if the request advances.",
                "Subsection (F) provides an accelerated single-stage docket for convictions reclassified from felonies to misdemeanors under Oklahoma law.",
            ],
            "citations": [CONSTITUTION, APPLICATION],
            "url": BOARD + "pardons-commutations/commutations.html",
        },
        "pardon": {
            "effect": "Forgives a specified offense. A pardon alone leaves the criminal record in place.",
            "decision": "The Governor may grant a pardon after a hearing and a favorable Board majority recommendation.",
            "citations": [CONSTITUTION],
            "url": BOARD + "pardons-commutations/pardons.html",
        },
        "parole": {
            "effect": "Allows supervised release under conditions while the sentence continues.",
            "decision": "A Board majority can grant parole for qualifying nonviolent offenses. In specified cases the Board may only recommend parole to the Governor.",
            "limit": "Consideration depends in part on the offense date. There is no single eligibility fraction.",
            "citations": [CONSTITUTION, PAROLE],
            "url": BOARD + "paroles-revocations.html",
        },
    }


def ok_ora_source_registry() -> Object:
    try:
        raw = files(__package__).joinpath(SNAPSHOT).read_bytes()
    except OSError:
        return {"status": "ABSTAIN_SNAPSHOT_UNAVAILABLE", "sources": []}
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        return {"status": "ABSTAIN_SNAPSHOT_MISMATCH", "sources": []}
    return {
        "status": "OK",
        "jurisdiction": "Oklahoma",
        "provenance": {"snapshot": SNAPSHOT, "sha256": DIGEST, "as_of": AS_OF},
        "sources": [
            entry
            for entry in json.loads(raw)
            if (parsed := urlsplit(entry["url"])).scheme == "https"
            and parsed.netloc in {"oklahoma.gov", "www.oscn.net"}
        ],
    }


# Only jurisdiction names, territories, federal cues, and postal abbreviations are used to reject queries.
OTHER_NAMES = re.compile(
    r"\b(?:alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|"
    r"florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|"
    r"maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|"
    r"nebraska|nevada|new (?:hampshire|jersey|mexico|york)|north (?:carolina|dakota)|"
    r"ohio|oregon|pennsylvania|rhode island|south (?:carolina|dakota)|tennessee|texas|"
    r"utah|vermont|virginia|west virginia|washington|wisconsin|wyoming|"
    r"district of columbia|puerto rico|guam|american samoa|virgin islands|"
    r"northern mariana islands|federal|presidential|bureau of prisons|bop|"
    r"tribal|military|court martial|immigration|"
    r"other states?|another state|out of state|non oklahoma|outside (?:of )?oklahoma|"
    r"calif|tex|fla|penn|conn|mich|minn|neb|nev|tenn|wis|wyo|colo|ariz|mont|kan)\b",
    re.I,
)
DOTTED_ABBREV = re.compile(
    r"(?<![A-Za-z])(Mass|Ill|Miss|Wash|Ore|Ark)\.",
    re.I,
)
# Title-case two-letter dotted state abbreviations (omitting Ct.=Court and ambiguous "Me.").
DOTTED_STATE_TITLE = re.compile(
    r"(?<![A-Za-z])(Va|Pa|Ga|La|Md|Mo|Ky|Vt)\.(?![A-Za-z])"
)
# Conversational "OK." or "OK so/how/what/then ..." opening a sentence.
_LEADING_CONVERSATIONAL_OK = re.compile(
    r"^\s*OK(?=(?:[.:;\-\u2013\u2014])|"
    r"\s+(?i:so|how|what|when|where|why|who|then|well|but|now|can|could|"
    r"do|does|did|is|are|will|would|please|thanks?|yes|no|yeah|sure|got|"
    r"wait|let|tell|explain|i|we|you|my)\b)"
)
FEDERAL_US = re.compile(
    r"(?<![A-Za-z])(?:u\.s\.|united states)\s+"
    r"(?:pardon|parole|clemency|commutation|prisons?|bureau|sentenc|convict|offense|court|foia|ora|open records|records)\b",
    re.I,
)
OTHER_CODES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR GU VI MP AS".split()
)


def ok_clemency_scope_check(query: str) -> Object:
    markers: set[str] = set()
    for m in DOTTED_ABBREV.finditer(query):
        markers.add(m.group(1).upper() + ".")
    for m in DOTTED_STATE_TITLE.finditer(query):
        markers.add(m.group(1).upper() + ".")
    if FEDERAL_US.search(query):
        markers.add("US_FEDERAL")
    normalized = re.sub(r"(?<![A-Za-z])W\.?\s*Va\.?(?![A-Za-z])", " WV ", query, flags=re.I)
    normalized = re.sub(
        r"(?<![A-Za-z])([A-Za-z])\.\s?([A-Za-z])\.(?![A-Za-z])", r"\1\2", normalized
    )
    # Strip court abbreviation "Ct." (title case with period) so it does not match Connecticut.
    normalized = re.sub(r"(?<![0-9A-Za-z])Ct\.(?![0-9A-Za-z])", " Court ", normalized)
    # Strip interjection "OK," / "OK!" / "OK?" and leading conversational "OK." / "OK so/how/what/then ...".
    normalized_no_interj = re.sub(r"(?<![0-9A-Za-z])OK(?=[,!?])", " ", normalized)
    normalized_no_interj = _LEADING_CONVERSATIONAL_OK.sub(" ", normalized_no_interj)
    # Tokenize standalone alphabetic words without splitting digits from ordinals (e.g., "2nd").
    raw_tokens = re.findall(r"(?<![0-9A-Za-z])[A-Za-z]+(?![0-9A-Za-z])", normalized_no_interj)
    words = " ".join(raw_tokens)
    tokens = re.sub(r"\bIN (?=OK(?:LA(?:HOMA)?)?\b)", "", words).split()
    all_caps = bool(words) and words.isupper()
    # Preserve common words such as "in", "or", "as", and "me" in ordinary questions and ALL-CAPS prose.
    ambiguous = {"in", "or", "as", "me", "hi", "id", "oh", "al", "co", "de", "la"}
    for m in OTHER_NAMES.finditer(words):
        markers.add(" ".join(m.group(0).upper().split()))
    for t in tokens:
        code = t.upper()
        if code not in OTHER_CODES:
            continue
        if t.isupper():
            if not (all_caps and t.lower() in ambiguous):
                markers.add(code)
        elif t.islower() and t not in ambiguous:
            markers.add(code)
    if markers:
        status = "OUT_OF_SCOPE_NON_OKLAHOMA"
        matched = sorted(markers)
    elif re.search(r"\b(?:oklahoma|okla)\b", words, re.I) or "OK" in tokens:
        status = "IN_SCOPE_OKLAHOMA"
        matched = ["OKLAHOMA"]
    else:
        status = "ABSTAIN_UNCLEAR_JURISDICTION"
        matched = []
    return {
        "status": status,
        "in_scope": status == "IN_SCOPE_OKLAHOMA",
        "matched_markers": matched,
    }


TOOLS = [
    Tool(
        ok_commutation_process_overview,
        "Compare Oklahoma commutation, pardon and parole with primary sources.",
    ),
    Tool(
        ok_ora_source_registry,
        "List Oklahoma agency sources from a fixed snapshot. No requests are submitted.",
    ),
    Tool(
        ok_clemency_scope_check,
        "Classify explicit jurisdiction markers only. Omit personal details.",
        ("query",),
    ),
]


def check_snapshot() -> tuple[bool, str]:
    try:
        raw = files(__package__).joinpath(SNAPSHOT).read_bytes()
    except OSError:
        return False, "snapshot unreadable"
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        return False, "snapshot sha256 mismatch"
    return True, f"{SNAPSHOT} sha256 verified as_of={AS_OF}"


def main(argv: list[str] | None = None) -> None:
    run_cli(Session(__name__, NOTICE, TOOLS), check_snapshot, argv)
