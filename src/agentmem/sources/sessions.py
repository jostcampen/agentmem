"""Learn from agent session logs: find user turns that reveal a knowledge gap (a correction the agent should not have
needed) and turn them into proposals.

Config (agentmem.json):
  "sources": {"sessions": {"claude": "~/.claude/projects", "codex": "~/.codex/sessions",
                           "exclude_cwd": ["private"], "skip_prefixes": ["Daily run"]}}
"""
import glob
import json
import os
import re
import time
from pathlib import Path
from typing import Callable, Dict, Iterator, List

SKIP = ("<", "[SYSTEM", "Caveat:", "This session is being continued", "# AGENTS.md")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return ""
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") in ("text", "input_text", "output_text"))
    return ""


def _clean(t: str) -> str:
    return re.sub(r"<system-reminder>.*?</system-reminder>", "", t or "", flags=re.S).strip()


def read_claude(path: str) -> Dict:
    cwd, turns, last = None, [], ""
    for line in open(path, errors="ignore"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("isSidechain"):
            continue
        if d.get("type") == "assistant":
            for c in (d.get("message") or {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "text" and c.get("text", "").strip():
                    last = c["text"]
        if d.get("type") != "user" or d.get("isMeta"):
            continue
        cwd = cwd or d.get("cwd")
        t = _clean(_text((d.get("message") or {}).get("content")))
        if t and not t.startswith(SKIP):
            turns.append({"i": len(turns), "ts": d.get("timestamp", ""), "agent_before": last[-600:], "text": t[:3000]})
    return {"tool": "claude", "session": Path(path).stem, "cwd": cwd or "", "turns": turns}


def read_codex(path: str) -> Dict:
    cwd, turns, last = None, [], ""
    for line in open(path, errors="ignore"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        p = d.get("payload") or {}
        if d.get("type") == "session_meta":
            cwd = p.get("cwd")
        if d.get("type") == "response_item" and p.get("type") == "message":
            t = _clean(_text(p.get("content")))
            if p.get("role") == "assistant" and t:
                last = t
            elif p.get("role") == "user" and t and not t.startswith(SKIP) and "<environment_context>" not in t[:40]:
                turns.append({"i": len(turns), "ts": d.get("timestamp", ""), "agent_before": last[-600:], "text": t[:3000]})
    return {"tool": "codex", "session": Path(path).stem, "cwd": cwd or "", "turns": turns}


def sessions(cfg: Dict, since: float) -> Iterator[Dict]:
    roots = [("claude", cfg.get("claude", "~/.claude/projects"), "*/*.jsonl", read_claude),
             ("codex", cfg.get("codex", "~/.codex/sessions"), "**/*.jsonl", read_codex)]
    excl = cfg.get("exclude_cwd", [])
    for _, root, pattern, reader in roots:
        if not root:
            continue
        for f in glob.glob(os.path.join(os.path.expanduser(root), pattern), recursive=True):
            if os.path.getmtime(f) < since:
                continue
            s = reader(f)
            if s["turns"] and not any(x in s["cwd"] for x in excl):
                yield s


def candidate_turns(cfg: Dict, since: float) -> List[Dict]:
    skip = re.compile("^(" + "|".join(re.escape(p) for p in cfg.get("skip_prefixes", [])) + ")") if cfg.get("skip_prefixes") else None
    seen, out = set(), []
    since_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since))
    for s in sessions(cfg, since):
        human = [t for t in s["turns"] if not (skip and skip.match(t["text"]))]
        for t in human[1:]:
            if not (15 <= len(t["text"]) <= 1500) or (t["ts"] and t["ts"] < since_iso):
                continue
            key = t["text"][:150]
            if key in seen:  # forked sessions repeat turns
                continue
            seen.add(key)
            out.append({"id": f"{s['tool']}:{s['session']}#{t['i']}", "cwd": s["cwd"], "agent_before": t["agent_before"][-500:],
                        "text": t["text"][:900], "ts": t["ts"]})
    return out


GAP_PROMPT = """You label turns from a user's chats with coding agents. For each turn decide: does it reveal a KNOWLEDGE
GAP, i.e. the user corrects the agent or tells it something the agent should have known from durable, shared team
knowledge that would still be true in a later chat? Examples: where data or files live, how access works, how a
recurring workflow goes, a standing rule or preference of the user, a fact about the product, customers, tools or
setup, a known pitfall.
NOT a gap: feature requests, taste feedback on the current output, one-off instructions, approvals, topic changes,
new information that only matters for this task, pure UI taste.
For gaps write `statement`: one durable statement in {language} (max 180 chars) that would have prevented the mistake,
phrased as knowledge. People only as roles; the user may be named. `type`: rule | preference | howto | pitfall | fact |
decision. `tags`: 1-3 from this vocabulary only:
{vocab}
For non-gaps: gap=false, statement="", type="fact", tags=[]. One item per input id.
Turns (JSON lines; agent_before = end of the agent's previous message):
"""
GAP_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "gap": {"type": "boolean"}, "statement": {"type": "string"},
    "type": {"type": "string", "enum": ["rule", "preference", "howto", "pitfall", "fact", "decision"]},
    "tags": {"type": "array", "items": {"type": "string"}}}, "required": ["id", "gap", "statement", "type", "tags"]}}},
    "required": ["items"]}


def proposals_from_turns(turns: List[Dict], vocab: Dict[str, str], language: str, llm: Callable, batch: int = 30) -> List[Dict]:
    vocab_text = "\n".join(f"  {t}: {d}" for t, d in vocab.items())
    lang = {"de": "German", "en": "English"}.get(language, language)
    prompt = GAP_PROMPT.replace("{vocab}", vocab_text).replace("{language}", lang)
    out = []
    by_id = {t["id"]: t for t in turns}
    for i in range(0, len(turns), batch):
        chunk = turns[i:i + batch]
        payload = "\n".join(json.dumps({k: t[k] for k in ("id", "cwd", "agent_before", "text")}, ensure_ascii=False) for t in chunk)
        for it in llm(prompt + payload, GAP_SCHEMA).get("items", []):
            if it.get("gap") and it.get("statement") and it["id"] in by_id:
                t = by_id[it["id"]]
                out.append({"statement": it["statement"], "type": it["type"], "tags": it["tags"],
                            "source": [f"chat: {it['id']} · {(t['ts'] or '')[:10]}"],
                            "evidence": t["text"][:300], "origin": "user-correction"})
    return out
