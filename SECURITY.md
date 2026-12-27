# Security Policy — `open-legal-mcp`

## Reporting a Vulnerability

Please report security issues privately using the **Report a vulnerability** button on the
repository's **Security** tab (GitHub Private Vulnerability Reporting) before public disclosure.

## Credentials and Rotation

Offline mode is the default and uses no credentials or network access. When running
`citation_check_mcp --online`, credentials are read only from environment variables:

- `COURTLISTENER_API_TOKEN` for CourtListener Citation Lookup API v4
- `EXA_API_KEY` for Exa public legal web search (requires `--max-budget-usd <USD>`)

Never pass API tokens as CLI flags or store them in committed files. If a token is exposed,
revoke it immediately in the CourtListener or Exa dashboard, generate a replacement key,
update your local environment, and restart the MCP server process.
