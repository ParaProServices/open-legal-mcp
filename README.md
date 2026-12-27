# Open Legal MCP

Two local, read-only Python servers share a small stdio transport. Each process exposes only its own tools. Python 3.11 or later is required. Running from source and running the tests require only the standard library.

**General information only. This is not legal advice.** Clemency and public-records information covers Oklahoma only. In default offline mode, neither server accesses the network, assesses individual eligibility, recommends action, files requests, opens links, queries databases, or logs inputs. Optional `--online` mode is available on `citation_check_mcp` only (see [Opt-in online mode](#opt-in-online-mode-citation_check_mcp---online)) and sends queries to external services. Use public, nonpersonal inputs only—never submit client names, privileged facts, or case strategy. Your MCP client may retain its own history.

## Install and verify

Install from this checkout (not yet published to PyPI), then run `--check` to verify both entry points and data digests without hanging on stdin:

```sh
python3 -m pip install .
ok_clemency_ora_mcp --check
citation_check_mcp --check
```

On Windows, replace `python3` with `python`. To run directly from source without installing, set `$env:PYTHONPATH = "src"` (PowerShell) or `export PYTHONPATH=src` (POSIX):

```sh
python -B -m ok_clemency_ora_mcp
python -B -m citation_check_mcp
```

For a local MCP client, set the working directory to this project root and set its environment variable `PYTHONPATH` to `src`. Use `python` as the command and either `["-B", "-m", "ok_clemency_ora_mcp"]` or `["-B", "-m", "citation_check_mcp"]` as arguments. The servers wait for UTF-8, newline-delimited JSON-RPC 2.0 on stdin. Each response occupies one stdout line. Close stdin to exit.

### Connect a client (after `python -m pip install .`)

#### Antigravity (`~/.gemini/config/mcp_config.json` or `.agents/mcp_config.json`)

```json
{
  "mcpServers": {
    "ok_clemency_ora": { "command": "ok_clemency_ora_mcp", "args": [] },
    "citation_check": { "command": "citation_check_mcp", "args": [] }
  }
}
```

#### Claude Code (`.mcp.json`)

```json
{
  "mcpServers": {
    "ok_clemency_ora": { "type": "stdio", "command": "ok_clemency_ora_mcp", "args": [] },
    "citation_check": { "type": "stdio", "command": "citation_check_mcp", "args": [] }
  }
}
```

#### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.ok_clemency_ora]
command = "ok_clemency_ora_mcp"
args = []

[mcp_servers.citation_check]
command = "citation_check_mcp"
args = []
```

#### Cursor (`.cursor/mcp.json` or `~/.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "ok_clemency_ora": { "command": "ok_clemency_ora_mcp", "args": [] },
    "citation_check": { "command": "citation_check_mcp", "args": [] }
  }
}
```

#### Grok CLI (`~/.grok/config.toml` or `.grok/config.toml`)

```toml
[mcp_servers.ok_clemency_ora]
command = "ok_clemency_ora_mcp"
args = []

[mcp_servers.citation_check]
command = "citation_check_mcp"
args = []
```

Both servers implement the tools subset of [MCP 2025-06-18](https://modelcontextprotocol.io/specification/2025-06-18/server/tools). Send these lines in order, waiting for the initialization response before sending the notification.

```jsonl
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"example","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
```

For the Oklahoma server, try

```jsonl
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"ok_clemency_scope_check","arguments":{"query":"Oklahoma parole"}}}
```

For the citation server, try

```jsonl
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"verify_citation_against_catalog","arguments":{"citation":"515 U.S. 450 (1995)"}}}
```

The same JSON object appears in `result.structuredContent` and as serialized text in `result.content[0].text`. Each tool result has `not_legal_advice: true` and a scope disclaimer. A refusal or abstention is a normal tool result. Invalid tool names or arguments return JSON-RPC error `-32602`. Inputs are nonblank strings up to 512 characters each. The line limit is 65,536 bytes including the newline. Batches are unsupported.

## Oklahoma clemency and public sources

| Tool | Arguments | Result |
| --- | --- | --- |
| `ok_commutation_process_overview` | `{}` | Commutation, pardon and parole effects, decision makers, limits, `as_of` date, and source links |
| `ok_ora_source_registry` | `{}` | Seven Oklahoma Open Records Act (ORA, 51 O.S. § 24A.1 et seq.) public source records with titles, URLs, scope, available markers, `as_of` date, and snapshot digest |
| `ok_clemency_scope_check` | `query` | Jurisdiction classification and closed-vocabulary `matched_markers` |

The overview includes short excerpts from Okla. Const. art. VI, § 10 and 57 O.S. §§ 332.2 and 332.7, with primary links and separate summaries. The bundled [source snapshot](src/ok_clemency_ora_mcp/ok_primary_sources.json) is integrity-checked by SHA-256. The registry excludes the federal archive and returns Oklahoma agency and court links only. No docket entries, personal records or archive contents are bundled. A changed snapshot yields `ABSTAIN_SNAPSHOT_MISMATCH`. An unreadable file yields `ABSTAIN_SNAPSHOT_UNAVAILABLE`.

The scope check recognizes explicit state names, territories, federal cues, dotted abbreviations, and postal codes. Oklahoma, Okla., and standalone uppercase OK can produce `IN_SCOPE_OKLAHOMA`. Another recognized jurisdiction or federal/tribal/military marker takes precedence, including in mixed requests, and returns `OUT_OF_SCOPE_NON_OKLAHOMA`. Missing markers (including conversational `OK, ...`) yield `ABSTAIN_UNCLEAR_JURISDICTION`. This lexical check cannot resolve context or cities; use full state names. It never answers the query.

## Citation parsing and abstention

- `parse_legal_citation` takes one `citation` without a caption or pinpoint. It recognizes U.S., F.2d, F.3d, F.4th, P.2d, P.3d, OK, OK CR and O.S. formats. `PARSED` indicates structure only. Inspect `anomalies` for noncanonical forms. Unsupported text yields `ABSTAIN_UNRECOGNIZED_FORMAT`.
- `verify_citation_against_catalog` takes `citation` and optional `case_name` and `court` strings. Use the exact metadata in the [three-record catalog](src/citation_check_mcp/catalog.json). Each record links to its public source. No outside lookup occurs in this offline catalog tool.

For standard reporters, unknown court or year fields are null. For Oklahoma neutral citations, volume is the year and page is the decision number. For Oklahoma statutes, volume is the title and the section is separate. Page and court are null. Statutes cannot verify as cases.

| Verification status | Meaning |
| --- | --- |
| `VERIFIED_EXACT` | Canonical reporter, matching volume, page and year, and all supplied metadata agree with a catalog record. Only this status sets `verified` to true. |
| `METADATA_MISMATCH` | A known locator conflicts with supplied metadata. The result identifies the fields. |
| `ABSTAIN_NOT_IN_LOCAL_CATALOG` | No matching case locator, including unsupported text and statutes. This says nothing about whether a case exists. |
| `ABSTAIN_INCOMPLETE_OR_NONCANONICAL` | A known locator lacks a year or has format anomalies. |
| `ABSTAIN_CATALOG_MISMATCH` | The catalog digest differs from the reviewed copy. |
| `ABSTAIN_CATALOG_UNAVAILABLE` | The server could not read the catalog. |

Verification covers bibliographic metadata only. It does not establish a holding, precedential value or current validity. Review and update the corresponding SHA-256 digest and tests when deliberately replacing a data file.

## Opt-in online mode (`citation_check_mcp --online`)

Offline mode remains the default and behaves identically to prior releases: zero network calls, zero network module imports, and the same two offline tools. `ok_clemency_ora_mcp` stays strictly offline and rejects `--online`.

Pass `--online` to `citation_check_mcp` (or `open-legal-mcp citation_check_mcp --online`) to register two additional read-only tools with `openWorldHint: true`:

```sh
# Check local catalog, env var presence (never prints values), and Exa budget cap without network calls
citation_check_mcp --check --online --max-budget-usd 0.05

# Start citation_check_mcp in opt-in online mode
citation_check_mcp --online --max-budget-usd 0.05
```

### Privacy warning for online mode

When `--online` is enabled, tool inputs leave your machine:

- `verify_citation_online` sends submitted citations to **CourtListener** (Free Law Project). CourtListener's Citation Lookup API documentation states that submitted lookup text is not retained after processing, though errors and general API usage metadata may be logged; CourtListener is not a consumer reporting agency under the FCRA.
- `search_public_legal_web` sends submitted queries to **Exa**. Exa's Terms of Service permit retaining and using submitted queries.

**Never submit client names, confidential or privileged facts, or case strategy** to either online tool. Use public legal citations and public research queries only.

### Credentials and budget cap

- Credentials are read from environment variables only (never CLI flags or tool arguments):
  - `COURTLISTENER_API_TOKEN` for `verify_citation_online` (`Authorization: Token <token>`)
  - `EXA_API_KEY` for `search_public_legal_web` (`x-api-key`)
- `search_public_legal_web` is **fail-closed on spend**: it refuses to send any request unless `--max-budget-usd <USD>` is set at server startup. **The `--max-budget-usd` cap is tracked per server process and starts again after every server restart.** Estimated cost is reserved before each request (reconciled upward if Exa reports a higher `costDollars.total`), timeouts or broken replies remain counted as spent, and zero automatic retries occur. Estimates use Exa's published search pricing as of `2026-12-23` (`https://docs.exa.ai/reference/pricing.md`).

### Online tools and statuses

| Tool | Source | Purpose & verification boundary |
| --- | --- | --- |
| `verify_citation_online` | CourtListener Citation Lookup API v4 (`www.courtlistener.com`) | Checks one case citation (`citation`, optional `case_name`, optional `court`). **Among the online tools, only this tool can return `verified: true` (`VERIFIED_COURTLISTENER`); offline `verify_citation_against_catalog` can also return `verified: true` (`VERIFIED_EXACT`) for the bundled 3-record catalog.** Confirms case existence in CourtListener only—never holding, precedential value, or current validity. |
| `search_public_legal_web` | Exa `/search` (`api.exa.ai`) | Searches public legal web pages (`query`, optional `num_results` `1`–`10`, optional `search_type` `auto`/`fast`/`lite`/`instant`). **Always returns `verified: false` (`FOUND_NOT_VERIFIED`, labeled "found, not verified")** and never verifies a citation. |

Key rules for `verify_citation_online`:

- **One citation per call**: if text input yields more than one citation, returns `MULTIPLE_CITATIONS` (`verified: false`) and lists them without verifying any.
- **Case-name checking**: if `case_name` is supplied and does not match CourtListener's case name(s), returns `CASE_NAME_MISMATCH` (`verified: false`) and returns CourtListener's case name. If `case_name` is omitted, the result notes that only the citation was matched and the name was not checked.
- **No court guessing**: `court` is returned only when present in CourtListener's reply (`null` otherwise). If you supply `court` and CourtListener's reply did not include one—or the supplied court is too general to identify one specific court (for example `"Court"`, `"Oklahoma"`, or `"Court of Appeals"`)—`court_checked` is `false` and the note states it was not checked; if specific and conflicting, returns `COURT_MISMATCH` (`verified: false`).
- **Status semantics**: `NOT_FOUND` means not found in CourtListener and never proves a case does not exist. Distinct statuses cover `UNSUPPORTED_STATUTE`, `AMBIGUOUS_MULTIPLE_MATCHES`, `UNRECOGNIZED_FORMAT`, `RATE_LIMITED`, `AUTH_ERROR`, `SERVICE_UNAVAILABLE`, and `UNCONFIGURED_MISSING_TOKEN`. CourtListener's default free authenticated tier allows 5 requests/min, 50/hr, and 125/day (plus 60 valid citations/min on Citation Lookup).

Key statuses for `search_public_legal_web`: `FOUND_NOT_VERIFIED` (`verified: false`), `NOT_FOUND` (does not prove absence), `BUDGET_NOT_CONFIGURED`, `BUDGET_EXCEEDED`, `OUT_OF_CREDITS` (HTTP 402), `AUTH_ERROR` (HTTP 401/403), `RATE_LIMITED` (HTTP 429), `SERVICE_UNAVAILABLE`, `UNCONFIGURED_MISSING_KEY`, and `INVALID_PARAMETER`.

## Distribution, licensing, and tests

[Oklahoma manifest](server-ok-ora.json) (`io.github.ParaProServices/ok_clemency_ora_mcp`) and [citation manifest](server-citation-check.json) (`io.github.ParaProServices/citation_check_mcp`) follow the MCP Registry schema. Install from this local checkout until published to PyPI. The installed commands `open-legal-mcp ok_clemency_ora_mcp` and `open-legal-mcp citation_check_mcp` select the same servers as their individual console scripts (`ok_clemency_ora_mcp` and `citation_check_mcp`), and all three accept `--check`, `--version`, and `--help`. No package registry access is needed for local use.

PowerShell

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

POSIX

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

The offline suite includes interactive subprocess tests for both servers. The [MIT License](LICENSE) covers this package's software and its original metadata files (`src/citation_check_mcp/catalog.json` and `src/ok_clemency_ora_mcp/ok_primary_sources.json`). Linked third-party federal (U.S. Supreme Court / Library of Congress) and Oklahoma state agency, court, and legislative materials retain their own copyright, access, and reuse terms; verify reuse permissions directly with each linked source.

<!-- mcp-name: io.github.ParaProServices/ok_clemency_ora_mcp -->
<!-- mcp-name: io.github.ParaProServices/citation_check_mcp -->
