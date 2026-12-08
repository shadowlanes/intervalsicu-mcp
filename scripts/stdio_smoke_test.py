#!/usr/bin/env python3
"""Smoke-test the MCP server over stdio inside the image, without the proxy.

Sends initialize -> notifications/initialized -> tools/list, then optionally
calls one tool. Credentials are passed to Docker with --env-file, so they never
appear on a command line or in this script's output.

  python3 scripts/stdio_smoke_test.py                       # tools/list, dummy creds
  python3 scripts/stdio_smoke_test.py --env-file .env \
      --call icu_get_recent_activities --args '{"limit": 3}'
  python3 scripts/stdio_smoke_test.py --read-only           # read-only tool set
"""

import argparse
import json
import subprocess
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default="intervals-mcp:local")
    ap.add_argument("--env-file", help="env file with real credentials (e.g. .env)")
    ap.add_argument("--read-only", action="store_true")
    ap.add_argument("--command", default="intervals-mcp-launch",
                    help="intervals-mcp-launch (default) or intervals-icu-mcp")
    ap.add_argument("--call", help="tool name to call after tools/list")
    ap.add_argument("--args", default="{}", help="JSON arguments for --call")
    ap.add_argument("--list", action="store_true", help="print every tool name")
    a = ap.parse_args()

    cmd = ["docker", "run", "--rm", "-i", "--entrypoint", a.command]
    if a.env_file:
        cmd += ["--env-file", a.env_file]
    else:
        cmd += ["-e", "INTERVALS_ICU_API_KEY=dummy", "-e", "INTERVALS_ICU_ATHLETE_ID=i0",
                "-e", "EXTERNAL_URL=http://localhost", "-e", "PASSWORD=dummy"]
    cmd += ["-e", f"INTERVALS_MCP_READ_ONLY={'true' if a.read_only else 'false'}", a.image]

    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def send(msg):
        p.stdin.write(json.dumps(msg) + "\n")
        p.stdin.flush()

    def recv(want_id):
        for line in p.stdout:
            line = line.strip()
            if not line:
                continue
            msg = json.loads(line)
            if msg.get("id") == want_id:
                return msg
        raise SystemExit("server closed stdout before replying")

    send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "smoke-test", "version": "0"}}})
    init = recv(1)
    info = init["result"]["serverInfo"]
    print(f"initialize: {info['name']} {info.get('version')}")
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = recv(2)["result"]["tools"]
    ro = sum(1 for t in tools if (t.get("annotations") or {}).get("readOnlyHint") is True)
    print(f"tools/list: {len(tools)} tools ({ro} read-only, {len(tools) - ro} write/delete)")
    if a.list:
        for t in sorted(tools, key=lambda t: t["name"]):
            flag = "R" if (t.get("annotations") or {}).get("readOnlyHint") else "W"
            print(f"  [{flag}] {t['name']}")

    rc = 0
    if a.call:
        send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
              "params": {"name": a.call, "arguments": json.loads(a.args)}})
        res = recv(3)
        if "error" in res:
            print(f"tools/call {a.call}: JSON-RPC error {res['error']}")
            rc = 1
        else:
            r = res["result"]
            text = "".join(c.get("text", "") for c in r.get("content", []))
            print(f"tools/call {a.call}: isError={r.get('isError', False)}, {len(text)} chars")
            print(text[:1500])
            rc = 1 if r.get("isError") else 0

    p.stdin.close()
    p.wait(timeout=20)
    return rc


if __name__ == "__main__":
    sys.exit(main())
