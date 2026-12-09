"""Agent hooks (Claude Code / Codex hook JSON on stdin).

session-start: prints the system-prompt block for the session's cwd.
pre-tool: when a shell command matches an action (config `actions`), injects all current rules, pitfalls and howtos
for that action, once per session and action. Never blocks the tool call.
"""
import json
import os
import sys
import time
from pathlib import Path

from .prompt import render
from .query import fmt, query
from .store import KB


def _stdin() -> dict:
    try:
        return json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return {}


def _seen(session: str, action: str) -> bool:
    d = Path(os.environ.get("AGENTMEM_STATE_DIR") or Path(os.environ.get("TMPDIR", "/tmp")) / "agentmem-hooks")
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{session or 'nosession'}.json"
    try:
        seen = json.loads(f.read_text())
    except (OSError, ValueError):
        seen = {}
    if action in seen:
        return True
    seen[action] = time.time()
    f.write_text(json.dumps(seen))
    return False


def action_context(kb: KB, command: str, session: str = "") -> str:
    out = []
    for action in kb.actions_for_command(command):
        if session is not None and _seen(session, action):
            continue
        res = query(kb, [action], ["rule", "pitfall", "howto", "preference"])["entries"]
        if res:
            out.append(f"Knowledge base, {action} (check before running this):\n" + "\n".join(fmt(e) for e in res))
    return "\n\n".join(out)


def main(event: str, kb: KB) -> int:
    data = _stdin()
    try:
        if event == "session-start":
            text = render(kb, data.get("cwd") or os.getcwd())
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}, ensure_ascii=False))
        elif event == "pre-tool":
            cmd = (data.get("tool_input") or {}).get("command") or ""
            if isinstance(cmd, list):
                cmd = " ".join(str(c) for c in cmd)
            text = action_context(kb, cmd, data.get("session_id") or "") if cmd else ""
            if text:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}, ensure_ascii=False))
    except Exception:  # noqa: BLE001 - a hook must never break the agent
        return 0
    return 0
