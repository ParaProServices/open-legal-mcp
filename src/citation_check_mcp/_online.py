"""Opt-in online citation verification (CourtListener v4) and web search (Exa).

Imported lazily by ``citation_check_mcp`` ONLY when started with ``--online``.
Standard library only. Zero network calls happen unless a caller invokes one of
the opt-in online tools.
"""

from __future__ import annotations

import gzip
import http.client
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode, urlsplit

from citation_check_mcp import NOTICE as OFFLINE_NOTICE
from citation_check_mcp import parse_legal_citation
from legal_stdio import Object, Tool

COURTLISTENER_URL = "https://www.courtlistener.com/api/rest/v4/citation-lookup/"
COURTLISTENER_BASE_URL = "https://www.courtlistener.com"
COURTLISTENER_ALLOWED_HOSTS = frozenset({"www.courtlistener.com"})
COURTLISTENER_TOKEN_ENV = "COURTLISTENER_API_TOKEN"

EXA_SEARCH_URL = "https://api.exa.ai/search"
EXA_ALLOWED_HOSTS = frozenset({"api.exa.ai"})
EXA_API_KEY_ENV = "EXA_API_KEY"
EXA_PRICING_AS_OF = "2026-12-23"
EXA_PRICING_URL = "https://docs.exa.ai/reference/pricing.md"
EXA_PRICING_NOTICE = (
    f"Estimated using Exa published prices as of {EXA_PRICING_AS_OF}; "
    f"check {EXA_PRICING_URL} for current rates."
)
EXA_SEARCH_TYPES = ("auto", "fast", "lite", "instant")
EXA_UNIT_COST_USD: dict[str, Decimal] = {
    "lite": Decimal("0.004"),
    "instant": Decimal("0.004"),
    "auto": Decimal("0.007"),
    "fast": Decimal("0.007"),
}
EXA_DEFAULT_NUM_RESULTS = 5
EXA_MAX_NUM_RESULTS = 10

DEFAULT_TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MICRO = Decimal(1000000)
_TRANSPORT_ERRORS = (
    TimeoutError,
    OSError,
    zlib.error,
    http.client.HTTPException,
    ValueError,
    LookupError,
    EOFError,
    OverflowError,
)

ONLINE_NOTICE = (
    OFFLINE_NOTICE
    + " Online mode enabled: verify_citation_online sends citations to CourtListener "
    "(Free Law Project) and search_public_legal_web sends queries to Exa "
    "(which may retain queries under Exa's Terms). "
    "Exa results are found, not verified. Never submit client names, privileged facts, or case strategy."
)


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: str


PostFn = Callable[[str, bytes, dict[str, str], frozenset[str], float], HttpResponse]


def _redact_secret(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def _resolve_public_ips(host: str, port: int) -> list[tuple[int, str]]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"DNS lookup returned no addresses for {host}")
    resolved: list[tuple[int, str]] = []
    seen: set[str] = set()
    for family, _socktype, _proto, _canon, sockaddr in infos:
        ip_text = sockaddr[0]
        ip_obj = ipaddress.ip_address(ip_text)
        if not ip_obj.is_global:
            raise ValueError(f"Refused non-public IP address for {host}")
        if ip_text not in seen:
            seen.add(ip_text)
            resolved.append((family, ip_text))
    return resolved


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to a pre-validated public IP with SNI/hostname verification."""

    def __init__(
        self,
        host: str,
        *,
        connect_ip: str,
        port: int = 443,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        context: ssl.SSLContext,
    ) -> None:
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._connect_ip = connect_ip

    def connect(self) -> None:
        sock = socket.create_connection((self._connect_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


def _read_bounded(response: http.client.HTTPResponse, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise ValueError(f"Response exceeded maximum size of {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _decode_body(raw: bytes, encoding: str, limit: int) -> str:
    enc = (encoding or "").strip().lower()
    if enc == "gzip":
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        data = decompressor.decompress(raw, limit + 1)
        if len(data) > limit or not decompressor.eof or decompressor.unconsumed_tail:
            if len(data) > limit:
                raise ValueError(f"Decompressed response exceeded {limit} bytes")
            # Fallback to gzip.decompress check for truncated streams.
            data = gzip.decompress(raw)
            if len(data) > limit:
                raise ValueError(f"Decompressed response exceeded {limit} bytes")
    elif enc == "deflate":
        decompressor = zlib.decompressobj()
        data = decompressor.decompress(raw, limit + 1)
        if len(data) > limit:
            raise ValueError(f"Decompressed response exceeded {limit} bytes")
    elif enc in ("", "identity"):
        data = raw
    else:
        raise ValueError(f"Unsupported Content-Encoding: {enc!r}")
    return data.decode("utf-8", errors="replace")


def post_https(
    url: str,
    body: bytes,
    headers: dict[str, str],
    allowed_hosts: frozenset[str],
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> HttpResponse:
    """Guarded stdlib HTTPS POST: exact host allowlist, public-IP pinning, no redirects, no retries."""
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise ValueError("Only https:// URLs are allowed")
    host = (parsed.hostname or "").lower()
    if not host or host not in allowed_hosts:
        raise ValueError(f"Host not in allowlist: {host!r}")
    port = parsed.port or 443
    if port != 443:
        raise ValueError(f"Only HTTPS port 443 is allowed (got {port})")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    clean_headers: dict[str, str] = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "User-Agent": "open-legal-mcp/0.1.1",
    }
    for key, val in headers.items():
        if any(ch in key for ch in ("\r", "\n")) or any(ch in val for ch in ("\r", "\n")):
            raise ValueError(f"Invalid header control character for {key!r}")
        clean_headers[key] = val

    ips = _resolve_public_ips(host, port)
    ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED

    _family, connect_ip = ips[0]
    conn = _PinnedHTTPSConnection(
        host,
        connect_ip=connect_ip,
        port=port,
        timeout=timeout,
        context=ctx,
    )
    try:
        conn.request("POST", path, body=body, headers=clean_headers)
        resp = conn.getresponse()
        status = int(resp.status)
        if status in REDIRECT_STATUSES:
            raise ValueError(f"Refused HTTP redirect ({status})")
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        raw = _read_bounded(resp, MAX_RESPONSE_BYTES)
    finally:
        conn.close()

    text = _decode_body(raw, resp_headers.get("content-encoding", ""), MAX_RESPONSE_BYTES)
    return HttpResponse(status=status, headers=resp_headers, body=text)


class ProcessSpendGuard:
    """Fail-closed per-process Exa USD budget tracker (resets on server restart)."""

    def __init__(self, max_budget_usd: Decimal | None) -> None:
        if max_budget_usd is not None and max_budget_usd <= Decimal(0):
            raise ValueError("max_budget_usd must be > 0")
        self._max_micro = (
            int((max_budget_usd * _MICRO).to_integral_value())
            if max_budget_usd is not None
            else None
        )
        self._spent_micro = 0
        self._requests = 0

    @property
    def configured(self) -> bool:
        return self._max_micro is not None

    @staticmethod
    def _to_micro(amount: Decimal) -> int:
        return int((amount * _MICRO).to_integral_value())

    def reserve(self, cost_usd: Decimal) -> bool:
        if self._max_micro is None:
            return False
        delta = self._to_micro(cost_usd)
        if delta < 0 or self._spent_micro + delta > self._max_micro:
            return False
        self._spent_micro += delta
        self._requests += 1
        return True

    def reconcile_overage(self, additional_usd: Decimal) -> None:
        delta = self._to_micro(additional_usd)
        if delta > 0:
            self._spent_micro += delta

    def summary(self) -> Object:
        max_usd = (
            float(Decimal(self._max_micro) / _MICRO)
            if self._max_micro is not None
            else None
        )
        spent_usd = float(Decimal(self._spent_micro) / _MICRO)
        remaining_usd = (
            float(Decimal(max(0, self._max_micro - self._spent_micro)) / _MICRO)
            if self._max_micro is not None
            else None
        )
        return {
            "scope": "per_process_resets_on_restart",
            "max_budget_usd": max_usd,
            "spent_usd": spent_usd,
            "remaining_usd": remaining_usd,
            "requests_used": self._requests,
        }


# --- Legal case-name and court matching helpers ---

_NOISE_TOKENS = frozenset(
    {
        "the",
        "of",
        "in",
        "re",
        "ex",
        "parte",
        "rel",
        "et",
        "al",
        "a",
        "an",
        "for",
        "on",
        "behalf",
        "as",
        "dir",
        "director",
        "warden",
        "secretary",
        "sec",
        "governor",
        "gov",
        "attorney",
        "general",
        "commissioner",
        "commr",
        "superintendent",
        "jr",
        "sr",
        "ii",
        "iii",
        "iv",
        "esq",
        "aka",
        "dba",
        "matter",
        "application",
        "estate",
        "appeal",
        "petition",
    }
)

_TOKEN_SYNONYMS = {
    "department": "dept",
    "corporation": "corp",
    "company": "co",
    "incorporated": "inc",
    "limited": "ltd",
    "association": "assn",
    "commission": "commn",
    "board": "bd",
    "county": "cty",
    "municipal": "mun",
    "authority": "auth",
    "university": "univ",
    "hospital": "hosp",
    "national": "natl",
    "federal": "fed",
    "railroad": "rr",
    "railway": "ry",
    "insurance": "ins",
}


def _normalize_caption_text(raw: str) -> str:
    text = raw.lower().strip()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub(r"\bu\.\s*s\.\s*a\.?\b", "us", text)
    text = re.sub(r"\bu\.\s*s\.?\b", "us", text)
    text = re.sub(r"\bunited states of america\b", "us", text)
    text = re.sub(r"\bunited states\b", "us", text)
    text = re.sub(r"['\",.;:()\[\]/\\\-]+", " ", text)
    text = re.sub(r"\b(?:versus|vs)\b", "v", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


_US_STATE_NAMES = frozenset(
    {
        "alabama",
        "alaska",
        "arizona",
        "arkansas",
        "california",
        "colorado",
        "connecticut",
        "delaware",
        "district of columbia",
        "dc",
        "florida",
        "georgia",
        "hawaii",
        "idaho",
        "illinois",
        "indiana",
        "iowa",
        "kansas",
        "kentucky",
        "louisiana",
        "maine",
        "maryland",
        "massachusetts",
        "michigan",
        "minnesota",
        "mississippi",
        "missouri",
        "montana",
        "nebraska",
        "nevada",
        "new hampshire",
        "new jersey",
        "new mexico",
        "new york",
        "north carolina",
        "north dakota",
        "ohio",
        "oklahoma",
        "oregon",
        "pennsylvania",
        "puerto rico",
        "rhode island",
        "south carolina",
        "south dakota",
        "tennessee",
        "texas",
        "utah",
        "vermont",
        "virginia",
        "washington",
        "west virginia",
        "wisconsin",
        "wyoming",
        "guam",
        "virgin islands",
        "american samoa",
        "northern mariana islands",
    }
)


def _classify_gov_party(side: str) -> tuple[str, str | None] | None:
    """Return a canonical government-party tag when `side` names only a sovereign/government.

    Examples:
      'us' -> ('us', None)
      'state' / 'people' / 'commonwealth' -> ('generic_state', 'state' | ...)
      'state of oklahoma' / 'oklahoma' -> ('state', 'oklahoma')
      'us steel corp' / 'oklahoma city' / 'state farm ins co' -> None
    """
    s = side.removeprefix("the ").strip()
    if not s:
        return None
    if s == "us":
        return ("us", None)
    if s in _US_STATE_NAMES:
        canonical = "district of columbia" if s == "dc" else s
        return ("state", canonical)
    m = re.fullmatch(
        r"(state|people|commonwealth)(?: of(?: the (?:state|commonwealth) of)? (.+))?",
        s,
    )
    if not m:
        return None
    kind = m.group(1)
    qual = (m.group(2) or "").strip()
    if not qual:
        return ("generic_state", kind)
    if qual in _US_STATE_NAMES:
        canonical = "district of columbia" if qual == "dc" else qual
        return ("state", canonical)
    return None


def _side_tokens(side: str) -> set[str]:
    tokens: set[str] = set()
    for tok in side.split():
        mapped = _TOKEN_SYNONYMS.get(tok, tok)
        if mapped in _NOISE_TOKENS:
            continue
        if len(mapped) == 1 and mapped.isalpha():
            # Ignore middle initials like "L" in "Paul L. Gault".
            continue
        tokens.add(mapped)
    return tokens


def _party_side_matches(a: str, b: str) -> bool:
    if a == b:
        return True
    gov_a = _classify_gov_party(a)
    gov_b = _classify_gov_party(b)
    if gov_a is not None or gov_b is not None:
        # When either side is a government name, never use token-subset matching
        # (prevents 'United States' matching 'United States Steel Corp.' or 'State' matching 'State Farm').
        if gov_a is None or gov_b is None:
            return False
        kind_a, qual_a = gov_a
        kind_b, qual_b = gov_b
        if kind_a == "us" or kind_b == "us":
            return kind_a == "us" and kind_b == "us"
        if kind_a == "state" and kind_b == "state":
            return qual_a == qual_b
        if kind_a == "generic_state" and kind_b == "generic_state":
            return qual_a == qual_b
        # One side is bare 'state'/'people'/'commonwealth' and the other is a specific state.
        return True

    toks_a = _side_tokens(a)
    toks_b = _side_tokens(b)
    if not toks_a or not toks_b:
        return False
    if toks_a == toks_b:
        return True
    # Directional subset match: only the supplied side (a) may be shorter than the record side (b)
    # (e.g., "Obergefell" matches "James Obergefell", but "Wade Memorial Hospital" does not match "Wade").
    return toks_a <= toks_b


def _missing_case_name_words(supplied: str, candidate_names: list[str]) -> list[str]:
    """Return meaningful tokens in `supplied` absent from the closest candidate record name."""
    norm_supplied = _normalize_caption_text(supplied)
    if not norm_supplied or not candidate_names:
        return []
    supplied_parts = re.split(r"\s+v\s+", norm_supplied, maxsplit=1)
    best_missing: list[str] | None = None
    for raw_cand in candidate_names:
        norm_cand = _normalize_caption_text(raw_cand)
        if not norm_cand:
            continue
        cand_parts = re.split(r"\s+v\s+", norm_cand, maxsplit=1)
        missing: set[str] = set()
        if len(supplied_parts) == 2 and len(cand_parts) == 2:
            for s_part, c_part in zip(supplied_parts, cand_parts):
                if _classify_gov_party(s_part) is not None and _party_side_matches(s_part, c_part):
                    continue
                missing |= _side_tokens(s_part) - _side_tokens(c_part)
        else:
            missing = _side_tokens(norm_supplied) - _side_tokens(norm_cand)
        ordered = sorted(missing)
        if best_missing is None or len(ordered) < len(best_missing):
            best_missing = ordered
    return best_missing or []


_DATE_YEAR_RE = re.compile(r"^([1-9][0-9]{3})(?:\b|-)")
_PAREN_GROUP_RE = re.compile(r"\(([^()]+)\)")
_PAREN_TRAILING_YEAR_RE = re.compile(r"^(.*?)(?:^|\s)([1-9][0-9]{3})\s*$")
_DOCKET_PREFIX_RE = re.compile(
    r"(?:^|[\s,;:])(?:nos?\.?|docket(?:\s+nos?\.?)?|#)\s*$",
    re.I,
)
_NEUTRAL_YEAR_RE = re.compile(r"^\s*([1-9][0-9]{3})\s+[A-Za-z]{2,}(?:\s+[A-Za-z]+){0,3}\s+\d+\b")


def _extract_record_year(date_filed: Any) -> int | None:
    if not isinstance(date_filed, str):
        return None
    m = _DATE_YEAR_RE.match(date_filed.strip())
    return int(m.group(1)) if m else None


def _extract_freetext_year(citation: str) -> tuple[int | None, bool]:
    """Extract a year from a free-text citation (parenthetical or leading neutral year).

    Skips docket numbers following No., Nos., #, or Docket inside parentheses.
    Returns (year, conflicting_year). Multiple distinct years flag conflicting_year.
    """
    years: set[int] = set()
    for group in _PAREN_GROUP_RE.findall(citation):
        m = _PAREN_TRAILING_YEAR_RE.match(group.strip())
        if m is None:
            continue
        prefix, year_str = m.group(1), m.group(2)
        if _DOCKET_PREFIX_RE.search(prefix):
            continue
        years.add(int(year_str))
    neutral_match = _NEUTRAL_YEAR_RE.match(citation)
    if neutral_match is not None:
        years.add(int(neutral_match.group(1)))
    if not years:
        return None, False
    if len(years) > 1:
        return None, True
    return next(iter(years)), False


def _case_names_match(supplied: str, candidate_names: list[str]) -> bool:
    norm_supplied = _normalize_caption_text(supplied)
    if not norm_supplied:
        return False
    supplied_parts = re.split(r"\s+v\s+", norm_supplied, maxsplit=1)
    for raw_cand in candidate_names:
        norm_cand = _normalize_caption_text(raw_cand)
        if not norm_cand:
            continue
        if norm_supplied == norm_cand:
            return True
        cand_parts = re.split(r"\s+v\s+", norm_cand, maxsplit=1)
        if len(supplied_parts) == 2 and len(cand_parts) == 2:
            if _party_side_matches(supplied_parts[0], cand_parts[0]) and _party_side_matches(
                supplied_parts[1], cand_parts[1]
            ):
                return True
        elif (
            len(supplied_parts) == 1
            and len(cand_parts) == 1
            and _party_side_matches(supplied_parts[0], cand_parts[0])
        ):
            return True
    return False


_COURT_WORD_ABBREVS = {
    "ct": "court",
    "app": "appeals",
    "crim": "criminal",
    "civ": "civil",
    "sup": "supreme",
    "dist": "district",
    "cir": "circuit",
    "okla": "oklahoma",
    "fed": "federal",
    "1st": "first",
    "2d": "second",
    "2nd": "second",
    "3d": "third",
    "3rd": "third",
    "4th": "fourth",
    "5th": "fifth",
    "6th": "sixth",
    "7th": "seventh",
    "8th": "eighth",
    "9th": "ninth",
    "10th": "tenth",
    "11th": "eleventh",
}

_CIRCUIT_IDS = frozenset(
    {
        "first",
        "second",
        "third",
        "fourth",
        "fifth",
        "sixth",
        "seventh",
        "eighth",
        "ninth",
        "tenth",
        "eleventh",
        "federal",
        "dc",
    }
)
_CIRCUIT_CODE_ALIASES = {
    "ca1": "first",
    "ca2": "second",
    "ca3": "third",
    "ca4": "fourth",
    "ca5": "fifth",
    "ca6": "sixth",
    "ca7": "seventh",
    "ca8": "eighth",
    "ca9": "ninth",
    "ca10": "tenth",
    "ca11": "eleventh",
    "cafc": "federal",
    "cadc": "dc",
}
_CIRCUIT_ALLOWED_OTHER_WORDS = frozenset({"circuit", "court", "appeals", "of", "for", "the", "us"})
_CIRCUIT_DC_RE = re.compile(r"\b(?:district of columbia|d c)\b")
_CIRCUIT_US_RE = re.compile(r"\bu s\b")

_COURT_ALIASES = {
    "scotus": "supreme court of the us",
    "u s supreme court": "supreme court of the us",
    "us supreme court": "supreme court of the us",
    "supreme court of the us": "supreme court of the us",
    "okla": "oklahoma supreme court",
    "oklahoma supreme court": "oklahoma supreme court",
    "supreme court of oklahoma": "oklahoma supreme court",
    "oklahoma supreme": "oklahoma supreme court",
    "oklacrimapp": "oklahoma court of criminal appeals",
    "oklahoma criminal appeals": "oklahoma court of criminal appeals",
    "oklahoma court of criminal appeals": "oklahoma court of criminal appeals",
    "court of criminal appeals of oklahoma": "oklahoma court of criminal appeals",
    "oklacivapp": "oklahoma court of civil appeals",
    "oklahoma civil appeals": "oklahoma court of civil appeals",
    "oklahoma court of civil appeals": "oklahoma court of civil appeals",
    "court of civil appeals of oklahoma": "oklahoma court of civil appeals",
}

_SPECIFIC_CANONICAL_COURTS = frozenset(_COURT_ALIASES.values()) | frozenset(
    f"us court of appeals for the {cid} circuit" for cid in _CIRCUIT_IDS
)

_GENERIC_COURT_WORDS = frozenset(
    {
        "court",
        "courts",
        "of",
        "the",
        "for",
        "in",
        "and",
        "appeals",
        "appeal",
        "appellate",
        "supreme",
        "district",
        "circuit",
        "superior",
        "trial",
        "municipal",
        "county",
        "state",
        "federal",
        "criminal",
        "civil",
        "family",
        "probate",
        "bankruptcy",
        "tax",
        "claims",
        "us",
    }
)


def _canonicalize_us_circuit(expanded: str) -> str | None:
    """Recognize a U.S. Court of Appeals circuit by its words or CourtListener ID."""
    if expanded in _CIRCUIT_CODE_ALIASES:
        return f"us court of appeals for the {_CIRCUIT_CODE_ALIASES[expanded]} circuit"
    normalized = _CIRCUIT_DC_RE.sub("dc", expanded)
    normalized = _CIRCUIT_US_RE.sub("us", normalized)
    words = normalized.split()
    if "circuit" not in words:
        return None
    circuit_ids = [word for word in words if word in _CIRCUIT_IDS]
    if len(circuit_ids) != 1:
        return None
    other_words = [word for word in words if word != circuit_ids[0]]
    if any(word not in _CIRCUIT_ALLOWED_OTHER_WORDS for word in other_words):
        return None
    return f"us court of appeals for the {circuit_ids[0]} circuit"


def _normalize_court(raw: str) -> str:
    text = _normalize_caption_text(raw)
    if not text:
        return ""
    if text in _COURT_ALIASES:
        return _COURT_ALIASES[text]
    expanded = " ".join(_COURT_WORD_ABBREVS.get(tok, tok) for tok in text.split())
    if expanded in _COURT_ALIASES:
        return _COURT_ALIASES[expanded]
    circuit = _canonicalize_us_circuit(expanded)
    if circuit is not None:
        return circuit
    return expanded


def _is_too_general_court(raw: str) -> bool:
    """Return True when a supplied court string is too generic to identify one court."""
    norm = _normalize_court(raw)
    if not norm:
        return True
    if norm in _SPECIFIC_CANONICAL_COURTS:
        return False
    if norm in _US_STATE_NAMES or norm in {"us", "federal", "state"}:
        return True
    words = set(norm.split())
    return bool(words) and words <= _GENERIC_COURT_WORDS


def _courts_match(supplied: str, returned: str) -> bool:
    a = _normalize_court(supplied)
    b = _normalize_court(returned)
    if not a or not b:
        return False
    if a == b:
        return True
    toks_a = {t for t in a.split() if t not in {"of", "the", "for", "in", "and"}}
    toks_b = {t for t in b.split() if t not in {"of", "the", "for", "in", "and"}}
    return len(toks_a) >= 2 and toks_a == toks_b


def _is_non_url_string(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    s = value.strip()
    if not s:
        return False
    low = s.lower()
    return not low.startswith(("http://", "https://", "/api/"))


def _extract_court_from_cluster(cluster: dict[str, Any]) -> str | None:
    """Return court ONLY if explicitly present as a non-URL string in the reply; never guess."""
    for key in ("court_name", "court", "court_id"):
        val = cluster.get(key)
        if _is_non_url_string(val):
            return val.strip()
    docket = cluster.get("docket")
    if isinstance(docket, dict):
        for key in ("court_name", "court", "court_id"):
            val = docket.get(key)
            if _is_non_url_string(val):
                return val.strip()
    return None


def _extract_cluster_names(cluster: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for key in ("case_name", "case_name_full", "case_name_short"):
        val = cluster.get(key)
        if isinstance(val, str) and val.strip() and val.strip() not in names:
            names.append(val.strip())
    return names


def _cluster_url(cluster: dict[str, Any]) -> str | None:
    abs_url = cluster.get("absolute_url")
    if isinstance(abs_url, str) and abs_url.startswith("/"):
        return COURTLISTENER_BASE_URL + abs_url
    return None


def _summarize_cluster(cluster: dict[str, Any]) -> Object:
    names = _extract_cluster_names(cluster)
    return {
        "case_name": names[0] if names else None,
        "case_names": names,
        "court": _extract_court_from_cluster(cluster),
        "date_filed": cluster.get("date_filed") if isinstance(cluster.get("date_filed"), str) else None,
        "courtlistener_url": _cluster_url(cluster),
    }


def _extract_rate_limit_wait(body: str, headers: dict[str, str]) -> str | None:
    try:
        data = json.loads(body)
        if isinstance(data, dict):
            for key in ("wait_until", "wait_util"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    except ValueError:
        pass
    retry_after = headers.get("retry-after")
    if isinstance(retry_after, str) and retry_after.strip():
        return retry_after.strip()
    return None


def _valid_http_url(raw: Any) -> str | None:
    url = str(raw or "").strip()
    if not url:
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in ("http", "https"):
            return None
        if not parsed.hostname:
            return None
        _ = parsed.port
    except ValueError:
        return None
    return url


def _extract_exa_cost(payload: dict[str, Any]) -> Decimal | None:
    cost_obj = payload.get("costDollars")
    if not isinstance(cost_obj, dict):
        return None
    total = cost_obj.get("total")
    if isinstance(total, bool) or not isinstance(total, (int, float)):
        return None
    if not math.isfinite(total) or total < 0:
        return None
    try:
        return Decimal(str(total))
    except InvalidOperation:
        return None


def build_online_tools(
    *,
    max_budget_usd: Decimal | None = None,
    post_fn: PostFn | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[list[Tool], ProcessSpendGuard]:
    """Create the two opt-in online tools bound to a per-process spend guard."""
    guard = ProcessSpendGuard(max_budget_usd)
    sender = post_fn or post_https

    def verify_citation_online(
        citation: str,
        case_name: str | None = None,
        court: str | None = None,
    ) -> Object:
        parsed = parse_legal_citation(citation)
        if parsed.get("kind") == "statute":
            return {
                "status": "UNSUPPORTED_STATUTE",
                "verified": False,
                "source": "courtlistener",
                "note": (
                    "CourtListener Citation Lookup checks case citations only; "
                    "statutes cannot be verified via this endpoint."
                ),
            }

        token = os.environ.get(COURTLISTENER_TOKEN_ENV, "").strip()
        if not token:
            return {
                "status": "UNCONFIGURED_MISSING_TOKEN",
                "verified": False,
                "source": "courtlistener",
                "note": (
                    f"{COURTLISTENER_TOKEN_ENV} environment variable is not set. "
                    "Set it in the environment (never as a CLI flag) to enable CourtListener lookup."
                ),
            }

        if parsed.get("kind") == "case":
            form_fields = {
                "volume": str(parsed["volume"]),
                "reporter": str(parsed["reporter"]),
                "page": str(parsed["page"]),
            }
        else:
            form_fields = {"text": citation.strip()}
        encoded = urlencode(form_fields).encode("utf-8")

        try:
            resp = sender(
                COURTLISTENER_URL,
                encoded,
                {
                    "Authorization": f"Token {token}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                COURTLISTENER_ALLOWED_HOSTS,
                timeout,
            )
        except _TRANSPORT_ERRORS as exc:
            return {
                "status": "SERVICE_UNAVAILABLE",
                "verified": False,
                "source": "courtlistener",
                "note": _redact_secret(
                    f"CourtListener request failed ({type(exc).__name__}): {exc}",
                    token,
                ),
            }

        if resp.status in (401, 403):
            return {
                "status": "AUTH_ERROR",
                "verified": False,
                "source": "courtlistener",
                "http_status": resp.status,
                "note": f"CourtListener rejected credentials (HTTP {resp.status}).",
            }
        if resp.status == 429:
            return {
                "status": "RATE_LIMITED",
                "verified": False,
                "source": "courtlistener",
                "http_status": 429,
                "wait_until": _extract_rate_limit_wait(resp.body, resp.headers),
                "note": "CourtListener rate limit reached. Wait before retrying.",
            }
        if resp.status != 200:
            return {
                "status": "SERVICE_UNAVAILABLE",
                "verified": False,
                "source": "courtlistener",
                "http_status": resp.status,
                "note": f"CourtListener returned HTTP {resp.status}.",
            }

        try:
            payload = json.loads(resp.body)
            if not isinstance(payload, list):
                raise ValueError("CourtListener response must be a JSON list")
        except ValueError as exc:
            return {
                "status": "SERVICE_UNAVAILABLE",
                "verified": False,
                "source": "courtlistener",
                "note": _redact_secret(f"Malformed CourtListener response: {exc}", token),
            }

        if not payload:
            return {
                "status": "NOT_FOUND",
                "verified": False,
                "source": "courtlistener",
                "note": (
                    "Citation was not found in CourtListener. "
                    "Not found does not prove the case does not exist."
                ),
            }

        if len(payload) > 1:
            citations_found = []
            for item in payload:
                if not isinstance(item, dict):
                    continue
                cit = item.get("citation")
                if not isinstance(cit, str) or not cit.strip():
                    norms = item.get("normalized_citations")
                    cit = norms[0] if isinstance(norms, list) and norms else None
                if isinstance(cit, str) and cit.strip():
                    citations_found.append(cit.strip())
            return {
                "status": "MULTIPLE_CITATIONS",
                "verified": False,
                "source": "courtlistener",
                "citations_found": citations_found,
                "note": (
                    "Multiple citations were found in the input. "
                    "Pass one citation per call; none was verified."
                ),
            }

        entry = payload[0]
        if not isinstance(entry, dict):
            return {
                "status": "SERVICE_UNAVAILABLE",
                "verified": False,
                "source": "courtlistener",
                "note": "Malformed CourtListener citation entry.",
            }

        item_status = entry.get("status")
        norm_cits = [
            str(c)
            for c in (entry.get("normalized_citations") or [])
            if isinstance(c, str) and c.strip()
        ]
        raw_clusters = entry.get("clusters")
        clusters = [c for c in raw_clusters if isinstance(c, dict)] if isinstance(raw_clusters, list) else []

        if item_status == 429:
            return {
                "status": "RATE_LIMITED",
                "verified": False,
                "source": "courtlistener",
                "normalized_citations": norm_cits,
                "note": "CourtListener citation limit reached for this request.",
            }
        if item_status == 400:
            return {
                "status": "UNRECOGNIZED_FORMAT",
                "verified": False,
                "source": "courtlistener",
                "normalized_citations": norm_cits,
                "note": "CourtListener did not recognize the citation format or reporter.",
            }
        if item_status == 404 or not clusters:
            return {
                "status": "NOT_FOUND",
                "verified": False,
                "source": "courtlistener",
                "normalized_citations": norm_cits,
                "note": (
                    "Citation was not found in CourtListener. "
                    "Not found does not prove the case does not exist."
                ),
            }
        if item_status == 300 or len(clusters) > 1:
            return {
                "status": "AMBIGUOUS_MULTIPLE_MATCHES",
                "verified": False,
                "source": "courtlistener",
                "normalized_citations": norm_cits,
                "candidates": [_summarize_cluster(c) for c in clusters],
                "note": "Citation matched multiple cases in CourtListener; review candidates manually.",
            }
        if item_status != 200:
            return {
                "status": "SERVICE_UNAVAILABLE",
                "verified": False,
                "source": "courtlistener",
                "normalized_citations": norm_cits,
                "note": f"Unexpected CourtListener citation status: {item_status!r}.",
            }

        cluster = clusters[0]
        summary = _summarize_cluster(cluster)
        cluster_names = summary["case_names"]
        returned_court = summary["court"]
        returned_year = _extract_record_year(summary["date_filed"])

        anomalies = list(parsed.get("anomalies") or ())
        if parsed.get("kind") == "case":
            cited_year: int | None = (
                None if "expected_four_digit_year" in anomalies else parsed.get("year")
            )
            cited_court: str | None = parsed.get("court")
            has_conflicting_year = "conflicting_year" in anomalies
            has_conflicting_court = "conflicting_court" in anomalies
        else:
            cited_year, has_conflicting_year = _extract_freetext_year(citation)
            cited_court = None
            has_conflicting_court = False

        notes: list[str] = []
        case_name_checked = False
        if case_name is not None:
            case_name_checked = True
            if not cluster_names or not _case_names_match(case_name, cluster_names):
                missing_words = _missing_case_name_words(case_name, cluster_names)
                record_label = summary["case_name"] or "(unnamed record)"
                detail = (
                    f" Supplied name contains words not in the record ({', '.join(missing_words)}); "
                    f"record name is {record_label!r}."
                    if missing_words
                    else f" Record name is {record_label!r}."
                )
                return {
                    "status": "CASE_NAME_MISMATCH",
                    "verified": False,
                    "source": "courtlistener",
                    "case_name_checked": True,
                    "case_name_matched": False,
                    "courtlistener_case_name": summary["case_name"],
                    "courtlistener_case_names": cluster_names,
                    "court": returned_court,
                    "date_filed": summary["date_filed"],
                    "normalized_citations": norm_cits,
                    "courtlistener_url": summary["courtlistener_url"],
                    "note": (
                        "Citation matched a CourtListener record, but the supplied case_name "
                        f"did not match CourtListener's case name.{detail}"
                    ),
                }
            notes.append("Citation and case_name matched a CourtListener case record.")
        else:
            notes.append(
                "Only the citation was matched in CourtListener; no case_name was supplied, "
                "so the case name was not checked."
            )

        if has_conflicting_court:
            return {
                "status": "COURT_MISMATCH",
                "verified": False,
                "source": "courtlistener",
                "case_name_checked": case_name_checked,
                "court_checked": True,
                "court_matched": False,
                "case_name": summary["case_name"],
                "court": returned_court,
                "date_filed": summary["date_filed"],
                "normalized_citations": norm_cits,
                "courtlistener_url": summary["courtlistener_url"],
                "note": (
                    "Citation matched a CourtListener record, but the parenthetical court "
                    "in the citation conflicts with the reporter."
                ),
            }

        year_checked = False
        if has_conflicting_year:
            return {
                "status": "METADATA_MISMATCH",
                "verified": False,
                "fields": ["year"],
                "source": "courtlistener",
                "case_name_checked": case_name_checked,
                "year_checked": True,
                "year_matched": False,
                "case_name": summary["case_name"],
                "court": returned_court,
                "date_filed": summary["date_filed"],
                "normalized_citations": norm_cits,
                "courtlistener_url": summary["courtlistener_url"],
                "note": (
                    "Citation matched a CourtListener record, but the citation contains "
                    "conflicting years."
                ),
            }
        if cited_year is not None:
            if returned_year is None:
                notes.append(
                    "CourtListener's reply did not include a usable date_filed year, "
                    "so the citation year was not checked."
                )
            else:
                year_checked = True
                if cited_year != returned_year:
                    return {
                        "status": "METADATA_MISMATCH",
                        "verified": False,
                        "fields": ["year"],
                        "source": "courtlistener",
                        "case_name_checked": case_name_checked,
                        "year_checked": True,
                        "year_matched": False,
                        "case_name": summary["case_name"],
                        "court": returned_court,
                        "date_filed": summary["date_filed"],
                        "normalized_citations": norm_cits,
                        "courtlistener_url": summary["courtlistener_url"],
                        "note": (
                            f"Citation matched a CourtListener record, but the citation year "
                            f"({cited_year}) did not match CourtListener's date_filed year "
                            f"({returned_year})."
                        ),
                    }
                notes.append("Citation year matched CourtListener's date_filed year.")
        else:
            notes.append("No year was read from the citation, so the year was not checked.")

        court_checked = False
        court_note_added = False
        if cited_court is not None and returned_court is not None:
            if _courts_match(cited_court, returned_court):
                if court is None:
                    court_checked = True
                    court_note_added = True
                    notes.append("Citation court matched CourtListener's court.")
            elif (
                _normalize_court(cited_court) in _SPECIFIC_CANONICAL_COURTS
                and _normalize_court(returned_court) in _SPECIFIC_CANONICAL_COURTS
            ):
                return {
                    "status": "COURT_MISMATCH",
                    "verified": False,
                    "source": "courtlistener",
                    "case_name_checked": case_name_checked,
                    "year_checked": year_checked,
                    "court_checked": True,
                    "court_matched": False,
                    "case_name": summary["case_name"],
                    "court": returned_court,
                    "date_filed": summary["date_filed"],
                    "normalized_citations": norm_cits,
                    "courtlistener_url": summary["courtlistener_url"],
                    "note": (
                        "Citation matched a CourtListener record, but the court indicated by "
                        "the citation did not match CourtListener's court."
                    ),
                }
            elif court is None:
                court_note_added = True
                notes.append(
                    "CourtListener's court could not be mapped to a known court, "
                    "so the court was not checked."
                )

        if court is not None:
            if returned_court is None:
                court_note_added = True
                notes.append(
                    "CourtListener's reply did not include a court name, "
                    "so the supplied court was not checked."
                )
            elif _is_too_general_court(court):
                court_note_added = True
                notes.append(
                    "The supplied court is too general to identify a specific court, "
                    "so the court was not checked."
                )
            else:
                court_checked = True
                court_note_added = True
                if not _courts_match(court, returned_court):
                    return {
                        "status": "COURT_MISMATCH",
                        "verified": False,
                        "source": "courtlistener",
                        "case_name_checked": case_name_checked,
                        "year_checked": year_checked,
                        "court_checked": True,
                        "court_matched": False,
                        "case_name": summary["case_name"],
                        "court": returned_court,
                        "date_filed": summary["date_filed"],
                        "normalized_citations": norm_cits,
                        "courtlistener_url": summary["courtlistener_url"],
                        "note": (
                            "Citation matched a CourtListener record, but the supplied court "
                            "did not match CourtListener's court."
                        ),
                    }
                notes.append("Supplied court matched CourtListener's court.")

        if not court_checked and not court_note_added:
            if returned_court is None:
                notes.append(
                    "CourtListener's reply did not include a court name, "
                    "so the court was not checked."
                )
            else:
                notes.append(
                    "No recognized court was read from the citation, "
                    "so the court was not checked."
                )

        notes.append(
            "CourtListener matching confirms case existence in CourtListener only, "
            "not holding, precedential value, or current validity."
        )
        return {
            "status": "VERIFIED_COURTLISTENER",
            "verified": True,
            "source": "courtlistener",
            "case_name_checked": case_name_checked,
            "year_checked": year_checked,
            "court_checked": court_checked,
            "case_name": summary["case_name"],
            "court": returned_court,
            "date_filed": summary["date_filed"],
            "normalized_citations": norm_cits,
            "courtlistener_url": summary["courtlistener_url"],
            "note": " ".join(notes),
        }

    def search_public_legal_web(
        query: str,
        num_results: str | None = None,
        search_type: str | None = None,
    ) -> Object:
        stype = (search_type or "auto").strip().lower()
        if stype not in EXA_SEARCH_TYPES:
            return {
                "status": "INVALID_PARAMETER",
                "verified": False,
                "verification_status": "error",
                "source": "exa",
                "source_kind": "web_search",
                "note": f"search_type must be one of: {', '.join(EXA_SEARCH_TYPES)}.",
            }
        if num_results is None:
            n_results = EXA_DEFAULT_NUM_RESULTS
        else:
            raw_n = num_results.strip()
            if not raw_n.isdigit() or not (1 <= int(raw_n) <= EXA_MAX_NUM_RESULTS):
                return {
                    "status": "INVALID_PARAMETER",
                    "verified": False,
                    "verification_status": "error",
                    "source": "exa",
                    "source_kind": "web_search",
                    "note": f"num_results must be an integer string between 1 and {EXA_MAX_NUM_RESULTS}.",
                }
            n_results = int(raw_n)

        unit_cost = EXA_UNIT_COST_USD[stype]
        base_meta: Object = {
            "verified": False,
            "source": "exa",
            "source_kind": "web_search",
            "pricing_as_of": EXA_PRICING_AS_OF,
            "pricing_url": EXA_PRICING_URL,
            "pricing_notice": EXA_PRICING_NOTICE,
            "estimated_unit_cost_usd": float(unit_cost),
        }

        if not guard.configured:
            return {
                **base_meta,
                "status": "BUDGET_NOT_CONFIGURED",
                "verification_status": "error",
                "budget": guard.summary(),
                "note": (
                    f"Exa search requires --max-budget-usd <USD> at server startup "
                    f"(per-process cap, resets on server restart). Estimated cost is "
                    f"${float(unit_cost):.4f}/call. {EXA_PRICING_NOTICE}"
                ),
            }

        api_key = os.environ.get(EXA_API_KEY_ENV, "").strip()
        if not api_key:
            return {
                **base_meta,
                "status": "UNCONFIGURED_MISSING_KEY",
                "verification_status": "error",
                "budget": guard.summary(),
                "note": (
                    f"{EXA_API_KEY_ENV} environment variable is not set. "
                    "Set it in the environment (never as a CLI flag) to enable Exa web search."
                ),
            }

        if not guard.reserve(unit_cost):
            return {
                **base_meta,
                "status": "BUDGET_EXCEEDED",
                "verification_status": "error",
                "budget": guard.summary(),
                "note": (
                    "Per-process --max-budget-usd limit reached. No request was sent. "
                    "Restart the server with a higher cap only if you intend to spend more."
                ),
            }

        body_bytes = json.dumps(
            {
                "query": query.strip(),
                "type": stype,
                "numResults": n_results,
                "contents": {"highlights": True},
            },
            allow_nan=False,
        ).encode("utf-8")

        try:
            resp = sender(
                EXA_SEARCH_URL,
                body_bytes,
                {
                    "x-api-key": api_key,
                    "Content-Type": "application/json",
                },
                EXA_ALLOWED_HOSTS,
                timeout,
            )
        except _TRANSPORT_ERRORS as exc:
            return {
                **base_meta,
                "status": "SERVICE_UNAVAILABLE",
                "verification_status": "error",
                "budget": guard.summary(),
                "note": _redact_secret(
                    f"Exa request failed ({type(exc).__name__}): {exc}. "
                    "Reserved spend remains counted; no automatic retry was performed.",
                    api_key,
                ),
            }

        if resp.status == 402:
            return {
                **base_meta,
                "status": "OUT_OF_CREDITS",
                "verification_status": "error",
                "http_status": 402,
                "budget": guard.summary(),
                "note": "Exa account is out of credits (HTTP 402).",
            }
        if resp.status in (401, 403):
            return {
                **base_meta,
                "status": "AUTH_ERROR",
                "verification_status": "error",
                "http_status": resp.status,
                "budget": guard.summary(),
                "note": f"Exa rejected credentials (HTTP {resp.status}).",
            }
        if resp.status == 429:
            return {
                **base_meta,
                "status": "RATE_LIMITED",
                "verification_status": "error",
                "http_status": 429,
                "budget": guard.summary(),
                "note": "Exa rate limit reached (HTTP 429). Wait before retrying.",
            }
        if resp.status != 200:
            return {
                **base_meta,
                "status": "SERVICE_UNAVAILABLE",
                "verification_status": "error",
                "http_status": resp.status,
                "budget": guard.summary(),
                "note": f"Exa returned HTTP {resp.status}.",
            }

        try:
            payload = json.loads(resp.body)
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ValueError("Exa response must be a JSON object with a 'results' list")
        except ValueError as exc:
            return {
                **base_meta,
                "status": "SERVICE_UNAVAILABLE",
                "verification_status": "error",
                "budget": guard.summary(),
                "note": _redact_secret(f"Malformed Exa response: {exc}", api_key),
            }

        reported_cost = _extract_exa_cost(payload)
        if reported_cost is not None and reported_cost > unit_cost:
            guard.reconcile_overage(reported_cost - unit_cost)

        results: list[Object] = []
        for item in payload["results"]:
            if not isinstance(item, dict):
                continue
            url = _valid_http_url(item.get("url"))
            if url is None:
                continue
            entry: Object = {
                "title": str(item.get("title") or "").strip(),
                "url": url,
                "published_date": item.get("publishedDate")
                if isinstance(item.get("publishedDate"), str)
                else None,
                "author": item.get("author") if isinstance(item.get("author"), str) else None,
            }
            raw_hl = item.get("highlights")
            if isinstance(raw_hl, list):
                clean_hl = [h.strip() for h in raw_hl if isinstance(h, str) and h.strip()]
                if clean_hl:
                    entry["highlights"] = clean_hl[:3]
            results.append(entry)

        if not results:
            return {
                **base_meta,
                "status": "NOT_FOUND",
                "verification_status": "not_found",
                "results": [],
                "budget": guard.summary(),
                "note": (
                    "No web pages were found in Exa search. "
                    "Not found does not prove the authority or page does not exist."
                ),
            }

        return {
            **base_meta,
            "status": "FOUND_NOT_VERIFIED",
            "verification_status": "found_not_verified",
            "results": results,
            "budget": guard.summary(),
            "note": (
                "Found, not verified. Exa returns web search pages only and NEVER verifies "
                "whether a legal citation exists or remains good law. Use verify_citation_online "
                "or official primary sources to verify citations."
            ),
        }

    tools = [
        Tool(
            verify_citation_online,
            "Check one case citation against CourtListener Citation Lookup API v4 "
            "(requires COURTLISTENER_API_TOKEN env var). Sends the citation to CourtListener "
            "(Free Law Project); never submit client names, privileged facts, or case strategy. "
            "Pass case_name to verify the name matches; if omitted, only the citation is checked. "
            "Not found never proves a case does not exist. Existence only, not holding or validity.",
            ("citation",),
            ("case_name", "court"),
            open_world=True,
            idempotent=True,
        ),
        Tool(
            search_public_legal_web,
            "Search public legal web pages via Exa (requires EXA_API_KEY env var and "
            "--max-budget-usd per-process cap, which resets on server restart). "
            "Sends the query to Exa (which may retain queries under Exa's Terms); never submit "
            "client names, privileged facts, or case strategy. Results are ALWAYS labeled "
            "found, not verified (verified=false) and never verify a citation.",
            ("query",),
            ("num_results", "search_type"),
            open_world=True,
            idempotent=False,
        ),
    ]
    return tools, guard


def parse_budget_usd(raw: str) -> Decimal:
    """Parse a positive finite USD cap for --max-budget-usd."""
    try:
        value = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise ValueError(f"Invalid --max-budget-usd value: {raw!r}") from exc
    if not value.is_finite() or value <= Decimal(0):
        raise ValueError("--max-budget-usd must be a finite number greater than 0")
    return value


def format_online_check(max_budget_usd: Decimal | None) -> str:
    """Return startup readiness summary without making network calls or printing secrets."""
    cl_state = "set" if os.environ.get(COURTLISTENER_TOKEN_ENV, "").strip() else "unset"
    exa_state = "set" if os.environ.get(EXA_API_KEY_ENV, "").strip() else "unset"
    if max_budget_usd is not None:
        budget_desc = (
            f"${float(max_budget_usd):.4f} USD "
            "(per-process cap; resets on server restart)"
        )
    else:
        budget_desc = "unset (search_public_legal_web disabled until --max-budget-usd is set; per-process cap resets on restart)"
    return (
        f"online: enabled | {COURTLISTENER_TOKEN_ENV}={cl_state} | "
        f"{EXA_API_KEY_ENV}={exa_state} | exa_budget={budget_desc}"
    )
