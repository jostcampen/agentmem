"""Install agentmem into Claude Code and Codex: SessionStart and PreToolUse hooks plus the MCP server.

Claude Code: hooks in ~/.claude/settings.json, MCP via `claude mcp add --scope user`.
Codex:       hooks in ~/.codex/hooks.json,      MCP via `codex mcp add`.
Every change is tagged with "agentmem" so `uninstall` removes exactly what was added.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List

MARK = "agentmem"


def launcher(kb: Path) -> List[str]:
    entry = Path(__file__).resolve().parents[2] / "bin" / "agentmem"
    return [sys.executable if sys.executable else "/usr/bin/python3", "-I", str(entry), "--dir", str(kb)]


def _cmd(argv: List[str]) -> str:
    return " ".join(f"'{a}'" if " " in a else a for a in argv)


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_suffix(path.suffix + ".agentmem-backup"))
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def _strip(hooks: dict) -> dict:
    for event, groups in list(hooks.items()):
        kept = [g for g in groups if not any(MARK in h.get("command", "") and "--dir" in h.get("command", "") for h in g.get("hooks", []))]
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event)
    return hooks


def _hook_groups(base: List[str], pre_tool: bool = True) -> dict:
    groups = {
        "SessionStart": [{"matcher": "startup|resume|clear|compact", "hooks": [
            {"type": "command", "command": _cmd(base + ["hook", "session-start"]), "timeout": 10}]}],
        "PreToolUse": [{"matcher": "Bash|shell|exec_command", "hooks": [
            {"type": "command", "command": _cmd(base + ["hook", "pre-tool"]), "timeout": 10}]}],
    }
    if not pre_tool:
        groups.pop("PreToolUse")
    return groups


def install(kb: Path, claude: bool = True, codex: bool = True, hooks_only: bool = False, codex_pre_tool: bool = False) -> List[str]:
    kb = kb.resolve()
    base = launcher(kb)
    done = []
    targets = []
    if claude:
        targets.append(("claude", Path("~/.claude/settings.json").expanduser()))
    if codex:
        targets.append(("codex", Path("~/.codex/hooks.json").expanduser()))
    for name, path in targets:
        data = _load(path)
        hooks = _strip(data.get("hooks", {}))
        # Codex: PreToolUse context injection is unverified, so only on request.
        for event, groups in _hook_groups(base, pre_tool=(name == "claude" or codex_pre_tool)).items():
            hooks.setdefault(event, []).extend(groups)
        data["hooks"] = hooks
        _save(path, data)
        done.append(f"{name}: hooks in {path}")
        if hooks_only:
            continue
        exe = shutil.which(name)
        if exe:
            subprocess.run([exe, "mcp", "remove", MARK] + (["--scope", "user"] if name == "claude" else []), capture_output=True)
            add = [exe, "mcp", "add"] + (["--scope", "user"] if name == "claude" else []) + [MARK, "--"] + base + ["mcp"]
            r = subprocess.run(add, capture_output=True, text=True)
            done.append(f"{name}: mcp server '{MARK}' " + ("added" if r.returncode == 0 else f"FAILED: {r.stderr.strip()[:200]}"))
    return done


def uninstall(claude: bool = True, codex: bool = True, hooks_only: bool = False) -> List[str]:
    done = []
    for name, path, on in (("claude", Path("~/.claude/settings.json").expanduser(), claude),
                           ("codex", Path("~/.codex/hooks.json").expanduser(), codex)):
        if not on:
            continue
        data = _load(path)
        if "hooks" in data:
            data["hooks"] = _strip(data["hooks"])
            _save(path, data)
            done.append(f"{name}: hooks removed")
        exe = None if hooks_only else shutil.which(name)
        if exe:
            subprocess.run([exe, "mcp", "remove", MARK] + (["--scope", "user"] if name == "claude" else []), capture_output=True)
            done.append(f"{name}: mcp server removed")
    return done
