"""Extract human turns from Claude Code and Codex session logs into one JSONL file.

Usage: python3 extract_sessions.py <out.jsonl> [days]
"""
import json, os, re, sys, time, glob
from pathlib import Path

HOME = Path.home()
DAYS = int(sys.argv[2]) if len(sys.argv) > 2 else 30
CUTOFF = time.time() - DAYS * 86400
SKIP_PREFIX = ("<", "[SYSTEM", "Caveat:", "This session is being continued")


def human_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return None
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") in ("text", "input_text", "output_text"))
    return None


def clean(t):
    t = re.sub(r"<system-reminder>.*?</system-reminder>", "", t or "", flags=re.S).strip()
    return t


def claude_sessions():
    for f in glob.glob(str(HOME / ".claude/projects/*/*.jsonl")):
        if os.path.getmtime(f) < CUTOFF:
            continue
        cwd, turns, tools, ts, last = None, [], 0, None, ""
        for line in open(f, errors="ignore"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("isSidechain"):
                continue
            if d.get("type") == "assistant":
                for c in (d.get("message") or {}).get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "tool_use":
                        tools += 1
                    if isinstance(c, dict) and c.get("type") == "text" and c.get("text", "").strip():
                        last = c["text"]
            if d.get("type") != "user" or d.get("isMeta"):
                continue
            cwd = cwd or d.get("cwd")
            ts = ts or d.get("timestamp")
            t = clean(human_text((d.get("message") or {}).get("content")))
            if t and not t.startswith(SKIP_PREFIX):
                turns.append({"i": len(turns), "tools_before": tools, "agent_before": last[-800:], "text": t[:3000]})
        if turns:
            yield {"tool": "claude", "session": Path(f).stem, "file": f, "cwd": cwd, "ts": ts, "tool_calls": tools, "turns": turns}


def codex_sessions():
    for f in glob.glob(str(HOME / ".codex/sessions/**/*.jsonl"), recursive=True):
        if os.path.getmtime(f) < CUTOFF:
            continue
        cwd, turns, tools, ts, originator, last = None, [], 0, None, None, ""
        for line in open(f, errors="ignore"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            p = d.get("payload") or {}
            if d.get("type") == "session_meta":
                cwd, ts, originator = p.get("cwd"), p.get("timestamp"), p.get("originator")
            if d.get("type") == "response_item" and p.get("type") in ("function_call", "custom_tool_call", "local_shell_call"):
                tools += 1
            if d.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "assistant":
                last = human_text(p.get("content")) or last
            if d.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "user":
                t = clean(human_text(p.get("content")))
                if t and not t.startswith(SKIP_PREFIX) and not t.startswith("# AGENTS.md") and "<environment_context>" not in t[:40]:
                    turns.append({"i": len(turns), "tools_before": tools, "agent_before": (last or "")[-800:], "text": t[:3000]})
        if turns:
            yield {"tool": "codex", "session": Path(f).stem, "file": f, "cwd": cwd, "ts": ts, "originator": originator, "tool_calls": tools, "turns": turns}


if __name__ == "__main__":
    n = 0
    with open(sys.argv[1], "w") as out:
        for s in list(claude_sessions()) + list(codex_sessions()):
            out.write(json.dumps(s, ensure_ascii=False) + "\n")
            n += 1
    print(n, "sessions")
