#!/usr/bin/env python3
"""End-to-end test of the deployed stack, the way an MCP client sees it.

1. GET /mcp without a token -> expect 401 + WWW-Authenticate resource_metadata
2. Discover protected-resource and authorization-server metadata
3. Dynamic client registration (public client, loopback redirect)
4. Authorization code + PKCE S256: password login, consent
5. Token exchange (form-urlencoded), then a refresh-token grant
6. MCP over Streamable HTTP with the bearer token: initialize, tools/list,
   and optionally one tools/call

Standard library only. The password is read from the env file (PASSWORD=...)
and never printed.

  python3 scripts/oauth_e2e_test.py --url http://localhost:8080/mcp --env-file .env
  python3 scripts/oauth_e2e_test.py --url https://intervals.example.com/mcp \
      --env-file .env --call icu_get_recent_activities --args '{"limit": 3}'
"""

import argparse
import base64
import hashlib
import http.cookiejar
import json
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request

REDIRECT_URI = "http://127.0.0.1:53682/callback"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def read_password(env_file: str) -> str:
    for line in open(env_file):
        line = line.strip()
        if line.startswith("PASSWORD="):
            v = line.split("=", 1)[1].strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            return v
    raise SystemExit(f"no PASSWORD= line in {env_file} (PASSWORD_HASH-only setups: use --password-prompt)")


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar), NoRedirect())

    def req(self, method, url, data=None, headers=None):
        """Return (status, headers, body) without following redirects."""
        r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        try:
            with self.opener.open(r, timeout=60) as resp:
                return resp.status, resp.headers, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode("utf-8", "replace")


def ok(msg):
    print(f"  ok  {msg}")


def fail(msg):
    raise SystemExit(f"FAIL  {msg}")


def parse_sse_or_json(body: str, want_id):
    body = body.strip()
    if body.startswith("{"):
        return json.loads(body)
    for line in body.splitlines():
        if line.startswith("data:"):
            msg = json.loads(line[5:].strip())
            if msg.get("id") == want_id:
                return msg
    fail(f"no JSON-RPC response with id={want_id} in: {body[:300]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="the MCP endpoint, e.g. https://host/mcp")
    ap.add_argument("--env-file", default=".env")
    ap.add_argument("--password-prompt", action="store_true", help="ask for the password instead")
    ap.add_argument("--call", help="tool to call after tools/list")
    ap.add_argument("--args", default="{}")
    a = ap.parse_args()

    if a.password_prompt:
        import getpass
        password = getpass.getpass("proxy password: ")
    else:
        password = read_password(a.env_file)

    c = Client()
    mcp_url = a.url.rstrip("/")
    base = mcp_url.rsplit("/", 1)[0] + "/"

    print("1. unauthenticated request")
    st, h, _ = c.req("POST", mcp_url, b"{}", {"Content-Type": "application/json"})
    www = h.get("WWW-Authenticate", "")
    if st != 401 or "resource_metadata" not in www:
        fail(f"expected 401 with resource_metadata, got {st} {www!r}")
    ok(f"401, WWW-Authenticate: {www}")
    prm_url = re.search(r'resource_metadata="([^"]+)"', www).group(1)

    print("2. discovery")
    st, _, body = c.req("GET", prm_url)
    prm = json.loads(body)
    if prm.get("resource") != mcp_url:
        fail(f"protected-resource 'resource' is {prm.get('resource')!r}, expected {mcp_url!r}")
    ok(f"protected resource: resource={prm['resource']}")
    as_url = prm["authorization_servers"][0].rstrip("/") + "/.well-known/oauth-authorization-server"
    st, _, body = c.req("GET", as_url)
    asm = json.loads(body)
    if "S256" not in asm.get("code_challenge_methods_supported", []):
        fail("authorization server does not advertise PKCE S256")
    if not asm.get("registration_endpoint"):
        fail("authorization server has no registration_endpoint (DCR)")
    ok(f"authorization server: issuer={asm['issuer']}, PKCE S256, DCR")

    print("3. dynamic client registration")
    reg = {"client_name": "oauth-e2e-test", "redirect_uris": [REDIRECT_URI],
           "grant_types": ["authorization_code", "refresh_token"],
           "response_types": ["code"], "token_endpoint_auth_method": "none"}
    st, _, body = c.req("POST", asm["registration_endpoint"], json.dumps(reg).encode(),
                        {"Content-Type": "application/json"})
    if st not in (200, 201):
        fail(f"registration returned {st}: {body[:300]}")
    client_id = json.loads(body)["client_id"]
    ok(f"registered client_id={client_id[:8]}...")
    st, _, body = c.req("POST", asm["registration_endpoint"], json.dumps(
        dict(reg, redirect_uris=["https://claude.ai/api/mcp/auth_callback"])).encode(),
        {"Content-Type": "application/json"})
    if st not in (200, 201):
        fail(f"claude.ai redirect URI rejected: {st} {body[:200]}")
    ok("claude.ai callback redirect URI accepted at registration")

    print("4. authorization code + PKCE")
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    auth_url = asm["authorization_endpoint"] + "?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT_URI,
        "code_challenge": challenge, "code_challenge_method": "S256",
        "state": state, "resource": mcp_url})

    url, method, data, code = auth_url, "GET", None, None
    logged_in = consented = False
    for _ in range(15):
        st, h, body = c.req(method, url, data,
                            {"Content-Type": "application/x-www-form-urlencoded"} if data else {})
        if st in (301, 302, 303, 307, 308):
            loc = urllib.parse.urljoin(url, h["Location"])
            if loc.startswith(REDIRECT_URI):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
                if "error" in q:
                    fail(f"authorization error: {q}")
                if q.get("state", [None])[0] != state:
                    fail("state mismatch")
                code = q["code"][0]
                break
            url, method, data = loc, "GET", None
            continue
        if st != 200 and url.endswith("/.auth/login") and method == "POST":
            fail(f"login rejected with HTTP {st} (wrong password?)")
        if st != 200:
            fail(f"{method} {url} -> {st}: {body[:300]}")
        if 'name="password"' in body and logged_in:
            fail("still on the login page after submitting the password (wrong password?)")
        if 'name="password"' in body and not logged_in:
            rd = re.search(r'name="rd" value="([^"]*)"', body)
            form = {"password": password}
            if rd:
                form["rd"] = rd.group(1).replace("&amp;", "&")
            url, method = urllib.parse.urljoin(url, "/.auth/login"), "POST"
            data = urllib.parse.urlencode(form).encode()
            logged_in = True
            ok("login page: submitted password")
            continue
        if "Authorize" in body and "<form" in body and not consented:
            method, data = "POST", b""
            consented = True
            ok("consent page: approved")
            continue
        fail(f"unexpected page at {url}: {body[:300]}")
    if not code:
        fail("did not receive an authorization code")
    ok("authorization code received at loopback redirect")

    print("5. token endpoint (form-urlencoded)")
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
            "client_id": client_id, "code_verifier": verifier, "resource": mcp_url}
    st, _, body = c.req("POST", asm["token_endpoint"], urllib.parse.urlencode(form).encode(),
                        {"Content-Type": "application/x-www-form-urlencoded"})
    if st != 200:
        fail(f"token exchange {st}: {body[:300]}")
    tok = json.loads(body)
    ok(f"access token (type {tok.get('token_type')}, expires_in {tok.get('expires_in')}), "
       f"refresh token {'present' if tok.get('refresh_token') else 'MISSING'}")
    if tok.get("refresh_token"):
        st, _, body = c.req("POST", asm["token_endpoint"], urllib.parse.urlencode({
            "grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
            "client_id": client_id, "resource": mcp_url}).encode(),
            {"Content-Type": "application/x-www-form-urlencoded"})
        if st != 200:
            fail(f"refresh grant {st}: {body[:300]}")
        tok = json.loads(body)
        ok("refresh_token grant issued a new access token")

    print("6. MCP over Streamable HTTP")
    hdrs = {"Authorization": f"Bearer {tok['access_token']}", "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"}

    def rpc(msg):
        st, h, body = c.req("POST", mcp_url, json.dumps(msg).encode(), hdrs)
        if st >= 400:
            fail(f"MCP {msg.get('method')} -> {st}: {body[:300]}")
        if h.get("Mcp-Session-Id"):
            hdrs["Mcp-Session-Id"] = h["Mcp-Session-Id"]
        return parse_sse_or_json(body, msg["id"]) if "id" in msg else None

    init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "oauth-e2e-test", "version": "0"}}})
    info = init["result"]["serverInfo"]
    ok(f"initialize: {info['name']} {info.get('version')}")
    rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
    tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    ro = sum(1 for t in tools if (t.get("annotations") or {}).get("readOnlyHint") is True)
    ok(f"tools/list: {len(tools)} tools ({ro} read-only)")

    if a.call:
        res = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                   "params": {"name": a.call, "arguments": json.loads(a.args)}})
        if "error" in res:
            fail(f"tools/call error: {res['error']}")
        r = res["result"]
        text = "".join(x.get("text", "") for x in r.get("content", []))
        if r.get("isError"):
            fail(f"tools/call {a.call} returned isError: {text[:500]}")
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and "error" in payload:
            # intervals-icu-mcp reports upstream API errors in the body, not via isError
            fail(f"tools/call {a.call} returned an API error: {text[:500]}")
        ok(f"tools/call {a.call}: {len(text)} chars")
        print(text[:1500])

    bad = dict(hdrs, Authorization="Bearer not-a-real-token")
    st, _, _ = c.req("POST", mcp_url, b"{}", bad)
    if st != 401:
        fail(f"a bogus bearer token got {st}, expected 401")
    ok("bogus bearer token rejected with 401")
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
