"""Entry point: `python -m app.mcp_server`, launched by Claude Desktop over stdio.

Configuration comes from environment variables (set in Claude Desktop's config):
  AGENTPAY_AGENT_TOKEN  required: an agent token from POST /admin/agents (test-only, revocable)
  AGENTPAY_API_URL      optional: the Guard API, default http://127.0.0.1:8000

stdout carries the MCP protocol (JSON-RPC), so nothing else may be written there: every
message goes to stderr, which Claude Desktop saves to its MCP log.
"""

import logging
import os
import sys

import httpx

from app.mcp_server.server import build_server

DEFAULT_API_URL = "http://127.0.0.1:8000"


def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    token = os.environ.get("AGENTPAY_AGENT_TOKEN", "").strip()
    if not token:
        print(
            "agentpay MCP server: AGENTPAY_AGENT_TOKEN is not set. Create an agent with "
            "POST /admin/agents and put its token in the MCP server's env config.",
            file=sys.stderr,
        )
        return 1
    api_url = os.environ.get("AGENTPAY_API_URL", DEFAULT_API_URL).rstrip("/")
    url = httpx.URL(api_url)
    if url.scheme != "https" and url.host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"agentpay MCP server: warning: {api_url} is plain http on another machine, so the "
            "agent token travels unencrypted. Use https.",
            file=sys.stderr,
        )
    # trust_env=False: ignore HTTP(S)_PROXY etc., so the bearer token goes straight to the API.
    http = httpx.AsyncClient(
        base_url=api_url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=15,
        trust_env=False,
    )
    build_server(http).run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
