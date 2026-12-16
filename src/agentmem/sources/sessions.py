"""Learn from agent session logs, in two passes that both end as proposals for the curator:

1. Gaps: user turns that reveal a knowledge gap (a correction the agent should not have needed, or durable knowledge
   the user states inside a task). Every turn counts, the first one of a chat and long ones included.
2. Findings: what the agent found out by itself while working (a location, how access works, a pitfall and its fix)
   that a later agent would otherwise have to rediscover. One look per chat with a human in it.

Config (agentmem.json):
  "sources": {"sessions": {"claude": "~/.claude/projects", "codex": "~/.codex/sessions",
                           "exclude_cwd": ["private"], "skip_prefixes": ["Daily run"], "findings": true}}
"""
import glob
import json
import os
import re
import time
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

SKIP = ("<", "[SYSTEM", "Caveat:", "This session is being continued", "# AGENTS.md")
TURN_MAX = 6000        # longer user turns are pasted material, not something the user said
TURN_SHOWN = 3000      # of a turn, what the model reads (start and end)
FINDING_CHAT = 9000    # of one chat, what the model reads per run (the newest part)
FINDING_BATCH = 45000  # chats per model call, by size


def _shorten(t: str, limit: int) -> str:
    """Start and end of a long text: a rule inside a task is usually stated at one of the two."""
    if len(t) <= limit:
        return t
    head = limit * 2 // 3
    return t[:head] + " […] " + t[-(limit - head - 5):]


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
    cwd, turns, last, messages = None, [], "", []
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
                    messages.append({"role": "agent", "ts": d.get("timestamp", ""), "text": last})
        if d.get("type") != "user" or d.get("isMeta"):
            continue
        cwd = cwd or d.get("cwd")
        t = _clean(_text((d.get("message") or {}).get("content")))
        if t and not t.startswith(SKIP):
            turns.append({"i": len(turns), "ts": d.get("timestamp", ""), "agent_before": last[-600:], "text": t[:TURN_MAX + 1]})
            messages.append({"role": "user", "ts": d.get("timestamp", ""), "text": t})
    return {"tool": "claude", "session": Path(path).stem, "cwd": cwd or "", "turns": turns, "messages": messages}


def read_codex(path: str) -> Dict:
    cwd, turns, last, messages = None, [], "", []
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
                messages.append({"role": "agent", "ts": d.get("timestamp", ""), "text": t})
            elif p.get("role") == "user" and t and not t.startswith(SKIP) and "<environment_context>" not in t[:40]:
                turns.append({"i": len(turns), "ts": d.get("timestamp", ""), "agent_before": last[-600:], "text": t[:TURN_MAX + 1]})
                messages.append({"role": "user", "ts": d.get("timestamp", ""), "text": t})
    return {"tool": "codex", "session": Path(path).stem, "cwd": cwd or "", "turns": turns, "messages": messages}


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


def _skip(cfg: Dict):
    return re.compile("^(" + "|".join(re.escape(p) for p in cfg.get("skip_prefixes", [])) + ")") if cfg.get("skip_prefixes") else None


def _iso(since: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since))


def candidate_turns(cfg: Dict, since: float, loaded: Optional[List[Dict]] = None) -> List[Dict]:
    """The user's turns since the last run. The first turn of a chat counts too: a rule stated inside the task is
    knowledge like any correction (generated prompts go by skip_prefixes)."""
    skip, seen, out, since_iso = _skip(cfg), set(), [], _iso(since)
    for s in loaded if loaded is not None else sessions(cfg, since):
        for t in s["turns"]:
            if skip and skip.match(t["text"]):
                continue
            if not (15 <= len(t["text"]) <= TURN_MAX) or (t["ts"] and t["ts"] < since_iso):
                continue
            key = t["text"][:150]
            if key in seen:  # forked sessions repeat turns
                continue
            seen.add(key)
            out.append({"id": f"{s['tool']}:{s['session']}#{t['i']}", "cwd": s["cwd"], "agent_before": t["agent_before"][-500:],
                        "text": _shorten(t["text"], TURN_SHOWN), "ts": t["ts"]})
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
An empty agent_before marks the first turn of a chat, the task itself. The task is never a gap; it counts only if the
user states durable knowledge inside it (a standing rule, where something lives, how something works), and then the
statement is that knowledge alone. Long turns are shortened in the middle ("[…]").
For non-gaps: gap=false, statement="", type="fact", tags=[]. One item per input id.
Turns (JSON lines; agent_before = end of the agent's previous message):
"""
GAP_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "gap": {"type": "boolean"}, "statement": {"type": "string"},
    "type": {"type": "string", "enum": ["rule", "preference", "howto", "pitfall", "fact", "decision"]},
    "tags": {"type": "array", "items": {"type": "string"}}}, "required": ["id", "gap", "statement", "type", "tags"]}}},
    "required": ["items"]}


def _prompt(template: str, vocab: Dict[str, str], language: str) -> str:
    vocab_text = "\n".join(f"  {t}: {d}" for t, d in vocab.items())
    return template.replace("{vocab}", vocab_text).replace("{language}", {"de": "German", "en": "English"}.get(language, language))


def _batches(items: List[Dict], size, limit: int, count: int) -> Iterator[List[Dict]]:
    """Consecutive items for one model call: at most `count`, and at most `limit` characters unless one alone is longer."""
    chunk, total = [], 0
    for it in items:
        if chunk and (len(chunk) >= count or total + size(it) > limit):
            yield chunk
            chunk, total = [], 0
        chunk.append(it)
        total += size(it)
    if chunk:
        yield chunk


def proposals_from_turns(turns: List[Dict], vocab: Dict[str, str], language: str, llm: Callable, batch: int = 30) -> List[Dict]:
    prompt = _prompt(GAP_PROMPT, vocab, language)
    out = []
    by_id = {t["id"]: t for t in turns}
    for chunk in _batches(turns, lambda t: len(t["text"]) + len(t["agent_before"]), 40000, batch):
        payload = "\n".join(json.dumps({k: t[k] for k in ("id", "cwd", "agent_before", "text")}, ensure_ascii=False) for t in chunk)
        for it in llm(prompt + payload, GAP_SCHEMA).get("items", []):
            if it.get("gap") and it.get("statement") and it["id"] in by_id:
                t = by_id[it["id"]]
                out.append({"statement": it["statement"], "type": it["type"], "tags": it["tags"],
                            "source": [f"chat: {it['id']} · {(t['ts'] or '')[:10]}"],
                            "evidence": t["text"][:300], "origin": "user-correction"})
    return out


# ---------------------------------------------------------------- what the agent found out by itself
FINDING_PROMPT = """You read excerpts of chats between a user and a coding agent. Find what the AGENT found out by itself
while working (by reading code or files, running commands, hitting errors) that an agent in a later chat would otherwise
have to rediscover:
- where data, code, configuration or documents live
- how access or a recurring workflow really works
- a pitfall of a command, tool or environment, with its fix
- the actual cause of a recurring error
- a stable fact about the product, a customer setup or the tooling
A finding is durable (still true next month), specific (it names the path, command, setting or system) and settled in
the chat (the agent checked it; no guess, no plan, nothing the agent later took back).
NOT a finding: what this task changed or built, its status or results, what the user said (handled elsewhere), what
the agent was told by its instructions, general programming knowledge, secrets, personal data.
Most chats have none: then return no item for that chat. At most 3 per chat, the ones that save the most search work.
`statement`: one self-contained statement in {language} (max 180 chars), phrased as knowledge, not as a story of the
chat. People only as roles. `type`: howto (where/how) | pitfall | fact. `tags`: 1-3 from this vocabulary only:
{vocab}
`evidence`: a short quote (max 200 chars) from the agent's text that supports the statement. `id`: the id of the chat.
Chats (JSON lines; text = the newest part of the chat, USER and AGENT turns, shortened):
"""
FINDING_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "statement": {"type": "string"}, "type": {"type": "string", "enum": ["howto", "pitfall", "fact"]},
    "tags": {"type": "array", "items": {"type": "string"}}, "evidence": {"type": "string"}},
    "required": ["id", "statement", "type", "tags", "evidence"]}}}, "required": ["items"]}


def finding_chats(cfg: Dict, since: float, loaded: Optional[List[Dict]] = None) -> List[Dict]:
    """Per chat with a human in it: what the agent wrote since the last run, with the user's turns in between.
    Chats that consist only of a generated prompt (skip_prefixes) are left out."""
    skip, out, since_iso = _skip(cfg), [], _iso(since)
    for s in loaded if loaded is not None else sessions(cfg, since):
        if not any(not (skip and skip.match(t["text"])) for t in s["turns"]):
            continue
        new = [m for m in s.get("messages", []) if not m["ts"] or m["ts"] >= since_iso]
        if sum(len(m["text"]) for m in new if m["role"] == "agent") < 400:
            continue
        parts, total = [], 0
        for m in reversed(new):  # the newest part: the agent's closing messages say what it found
            line = ("AGENT: " + _shorten(m["text"], 1800)) if m["role"] == "agent" else ("USER: " + _shorten(m["text"], 500))
            if parts and total + len(line) > FINDING_CHAT:
                break
            parts.append(line)
            total += len(line)
        date = max((m["ts"] for m in new if m["ts"]), default="")[:10]
        out.append({"id": f"{s['tool']}:{s['session']}", "cwd": s["cwd"], "date": date, "text": "\n".join(reversed(parts))})
    return out


def proposals_from_findings(chats: List[Dict], vocab: Dict[str, str], language: str, llm: Callable) -> List[Dict]:
    """Proposals with confidence assumed: nobody confirmed them, the curator compares them like any other."""
    prompt = _prompt(FINDING_PROMPT, vocab, language)
    by_id, out, count = {c["id"]: c for c in chats}, [], {}
    for chunk in _batches(chats, lambda c: len(c["text"]), FINDING_BATCH, 12):
        payload = "\n".join(json.dumps({k: c[k] for k in ("id", "cwd", "text")}, ensure_ascii=False) for c in chunk)
        for it in llm(prompt + payload, FINDING_SCHEMA).get("items", []):
            c = by_id.get(it.get("id"))
            if not c or not it.get("statement") or count.get(c["id"], 0) >= 3:
                continue
            count[c["id"]] = count.get(c["id"], 0) + 1
            out.append({"statement": it["statement"][:200], "type": it["type"], "tags": it["tags"],
                        "source": [f"chat: {c['id']} · {c['date']}"], "evidence": it.get("evidence", "")[:300],
                        "origin": "agent-finding", "confidence": "assumed"})
    return out
