# syntax=docker/dockerfile:1
# Base: mcp-auth-proxy (OAuth 2.1 server + password login + Let's Encrypt TLS).
# Its ENTRYPOINT is the proxy; CMD is the stdio MCP server it bridges to /mcp.
ARG MCP_AUTH_PROXY_VERSION=2.11.1
FROM ghcr.io/sigbit/mcp-auth-proxy:${MCP_AUTH_PROXY_VERSION}

ARG INTERVALS_ICU_MCP_VERSION=5.10.0

# requirements.lock pins every transitive dependency (fastmcp, httpx, ...)
# so a rebuild months from now installs the same, tested set.
COPY requirements.lock /tmp/requirements.lock
RUN pip3 install --no-cache-dir --break-system-packages \
      -c /tmp/requirements.lock \
      "intervals-icu-mcp==${INTERVALS_ICU_MCP_VERSION}" \
 && rm /tmp/requirements.lock

COPY --chmod=0755 launcher.py /usr/local/bin/intervals-mcp-launch

CMD ["intervals-mcp-launch"]
