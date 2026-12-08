#!/usr/bin/env python3
"""Start intervals-icu-mcp over stdio, optionally in read-only mode.

mcp-auth-proxy runs this as its child command; it speaks MCP over stdio.

* Re-execs itself without PASSWORD / PASSWORD_HASH before the server
  loads: the child inherits the container env, and the MCP server has no
  use for the proxy's login secret.
* INTERVALS_MCP_READ_ONLY=true disables every tool whose annotations do not
  set readOnlyHint=true (all create/update/delete tools): they are neither
  listed nor callable. Upstream's INTERVALS_ICU_DELETE_MODE only
  gates deletes; this gates writes too.
"""

import asyncio
import os
import sys

_SECRETS = ("PASSWORD", "PASSWORD_HASH")
if any(k in os.environ for k in _SECRETS):
    # Re-exec with a clean environment: popping from os.environ alone would
    # still leave the secret readable in /proc/<pid>/environ.
    _env = {k: v for k, v in os.environ.items() if k not in _SECRETS}
    os.execve(sys.executable, [sys.executable, os.path.abspath(__file__), *sys.argv[1:]], _env)

TRUTHY = {"1", "true", "yes", "on"}


def _read_only_enabled() -> bool:
    return os.environ.get("INTERVALS_MCP_READ_ONLY", "").strip().lower() in TRUTHY


def _is_read_only(tool) -> bool:
    ann = tool.annotations
    if ann is None:
        return False
    # MCP SDK v2 field name; fall back to the v1 name for older SDKs.
    hint = getattr(ann, "read_only_hint", None)
    if hint is None and "read_only_hint" not in type(ann).model_fields:
        hint = getattr(ann, "readOnlyHint", None)
    return hint is True


def _apply_read_only(mcp) -> None:
    tools = asyncio.run(mcp.list_tools())
    writable = {t.name for t in tools if not _is_read_only(t)}
    if writable:
        # FastMCP visibility transform: disabled tools are neither listed nor callable.
        mcp.disable(names=writable, components={"tool"})
    remaining = len(asyncio.run(mcp.list_tools()))
    print(
        f"read-only mode: disabled {len(writable)} write/delete tools, "
        f"{remaining} read tools remain",
        file=sys.stderr,
    )
    if remaining != len(tools) - len(writable):
        sys.exit("read-only mode: failed to disable write tools; refusing to start")


def main() -> None:
    from intervals_icu_mcp import server

    if _read_only_enabled():
        _apply_read_only(server.mcp)
    server.main()


if __name__ == "__main__":
    main()
