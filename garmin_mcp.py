"""One read-only tool call to a garmin-connect MCP server over stdio.

GARMIN_MCP names an executable that starts the server (default `~/.garmin-mcp/run.sh`, the
launcher garmin-intervals-obsidian's activity poll uses too, so both share its login). Used for
what the bridge's archive doesn't have yet: the sets of a strength activity, today's blood
pressure and today's water.
"""
from __future__ import annotations

import datetime as dt
import json
import queue
import subprocess
import threading

from config import path_setting

MCP = path_setting("GARMIN_MCP", "~/.garmin-mcp/run.sh")


def mcp_call(tool: str, args: dict, timeout: float = 120) -> object:
    """Start the MCP server, initialize, call one tool, return its JSON result. Raises
    RuntimeError with the server's message when the tool reports an error."""
    proc = subprocess.Popen([str(MCP)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [lines.put(ln) for ln in proc.stdout] + [lines.put(None)], daemon=True).start()
    deadline = dt.datetime.now() + dt.timedelta(seconds=timeout)

    def send(msg: dict):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        proc.stdin.flush()

    def reply(want: int) -> dict:
        while True:
            left = (deadline - dt.datetime.now()).total_seconds()
            try:
                ln = lines.get(timeout=max(left, 0.1))
            except queue.Empty:
                raise TimeoutError(f"garmin MCP: no reply within {timeout:.0f} s") from None
            if ln is None:
                raise RuntimeError(f"garmin MCP exited (code {proc.poll()})")
            try:
                msg = json.loads(ln)
            except ValueError:
                continue  # not protocol output
            if msg.get("id") == want:
                if "error" in msg:
                    raise RuntimeError(f"garmin MCP: {msg['error'].get('message')}")
                return msg["result"]

    try:
        send({"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                                          "clientInfo": {"name": "health-planner", "version": "1"}}})
        reply(1)
        send({"method": "notifications/initialized"})
        send({"id": 2, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        res = reply(2)
    finally:
        try:
            proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    text = "".join(c.get("text", "") for c in res.get("content") or [] if c.get("type") == "text")
    if res.get("isError"):
        raise RuntimeError(text.strip() or "tool error")
    return json.loads(text) if text.strip() else None
