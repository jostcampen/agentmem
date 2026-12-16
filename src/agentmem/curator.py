"""Nightly curator: merge proposals into the knowledge base with fixed rules; the LLM only classifies.

Steps: collect (inbox + sources) -> normalise and compare against related current entries (LLM) -> apply
(new / duplicate / supersedes / conflict / reject) with validation on write -> maintenance checks -> report + commit.
"""
import datetime as dt
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import llm as llm_mod
from .model import TYPES, Entry, new_id, today
from .query import query, search
from .store import KB

COMPARE_PROMPT = """You are the curator of a team knowledge base for coding agents. Content language: {language}.
For each proposal decide how it relates to the RELATED current entries shown with it:
- new: genuinely new durable knowledge.
- duplicate: an existing entry already says this (give its id in `target`).
- supersedes: it replaces an existing entry that is now outdated or wrong (give the old id in `target`); use when the
  proposal is newer and stated by the user or backed by stronger evidence.
- conflict: it contradicts an existing entry and it is unclear which is right (give the id in `target`).
- reject: not durable, not checkable, private, or too vague (`reason`).
Then write the final form: `statement` (one sentence, max 180 chars, self-contained), `type` ({types}), `tags` (1-3,
only from the vocabulary), `body` (optional, max 40 words, "" if none).
Privacy: no names of private persons or team members except the user; no mail addresses, phone numbers, mail contents.
Vocabulary:
{vocab}

Proposals with related entries (JSON lines):
"""
COMPARE_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "pid": {"type": "string"}, "action": {"type": "string", "enum": ["new", "duplicate", "supersedes", "conflict", "reject"]},
    "target": {"type": "string"}, "reason": {"type": "string"}, "statement": {"type": "string"},
    "type": {"type": "string", "enum": list(TYPES)}, "tags": {"type": "array", "items": {"type": "string"}},
    "body": {"type": "string"}}, "required": ["pid", "action", "target", "reason", "statement", "type", "tags", "body"]}}},
    "required": ["items"]}


def _state_path(kb: KB) -> Path:
    return kb.root / ".agentmem" / "state.json"


def load_state(kb: KB) -> Dict:
    try:
        return json.loads(_state_path(kb).read_text())
    except (OSError, ValueError):
        return {}


def save_state(kb: KB, state: Dict) -> None:
    p = _state_path(kb)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=1))
    gi = kb.root / ".gitignore"
    if not gi.exists() or ".agentmem/" not in gi.read_text():
        with open(gi, "a") as f:
            f.write(".agentmem/\n")


def collect(kb: KB, llm: Callable, since: float) -> List[Dict]:
    props = []
    for f in sorted((kb.root / "inbox").glob("*.json")) if (kb.root / "inbox").is_dir() else []:
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
            p["_file"] = str(f)
            props.append(p)
        except (OSError, ValueError):
            continue
    src = kb.config.get("sources", {})
    if "sessions" in src:
        from .sources import sessions
        loaded = list(sessions.sessions(src["sessions"], since))
        language = kb.config.get("language", "en")
        turns = sessions.candidate_turns(src["sessions"], since, loaded)
        props += sessions.proposals_from_turns(turns, kb.vocabulary, language, llm)
        if src["sessions"].get("findings", True):  # what the agent found out by itself, as unconfirmed proposals
            chats = sessions.finding_chats(src["sessions"], since, loaded)
            props += sessions.proposals_from_findings(chats, kb.vocabulary, language, llm)
    return props


def related(kb: KB, p: Dict, k: int = 12) -> List[Entry]:
    seen, out = set(), []
    tags = [t for t in p.get("tags", []) if t in kb.vocabulary]
    for e in search(kb, p.get("statement", ""), limit=k)["entries"] + (query(kb, tags)["entries"][:k] if tags else []):
        if e.id not in seen:
            seen.add(e.id)
            out.append(e)
    return out[:k]


def compare(kb: KB, props: List[Dict], llm: Callable, batch: int = 15) -> List[Dict]:
    vocab = "\n".join(f"  {t}: {d}" for t, d in kb.vocabulary.items())
    lang = {"de": "German", "en": "English"}.get(kb.config.get("language", "en"), kb.config.get("language"))
    prompt = COMPARE_PROMPT.format(language=lang, types=" | ".join(TYPES), vocab=vocab)
    out = []
    for i in range(0, len(props), batch):
        chunk = props[i:i + batch]
        lines = []
        for n, p in enumerate(chunk):
            p["_pid"] = f"p{i + n}"
            lines.append(json.dumps({"pid": p["_pid"], "statement": p.get("statement"), "type": p.get("type"),
                                     "tags": p.get("tags"), "body": p.get("body", ""), "evidence": p.get("evidence", ""),
                                     "related": [{"id": e.id, "type": e.type, "statement": e.statement, "valid_from": e.valid_from}
                                                 for e in related(kb, p)]}, ensure_ascii=False))
        res = llm(prompt + "\n".join(lines), COMPARE_SCHEMA).get("items", [])
        by = {p["_pid"]: p for p in chunk}
        out += [dict(r, proposal=by[r["pid"]]) for r in res if r.get("pid") in by]
    return out


def apply(kb: KB, decisions: List[Dict], dry_run: bool = False) -> Dict:
    rep = {"new": [], "duplicate": [], "supersedes": [], "conflict": [], "reject": [], "invalid": []}
    for d in decisions:
        p, action = d["proposal"], d["action"]
        src = list(p.get("source") or []) or ["proposal: " + p.get("_pid", "?")]
        if action == "reject":
            rep["reject"].append({"statement": p.get("statement"), "reason": d.get("reason")})
            continue
        target = kb.entries.get(d.get("target", ""))
        if action == "duplicate" and target:
            for s in src:
                if s not in target.source:
                    target.source.append(s)
            if target.confidence == "assumed" and p.get("origin") == "user-correction":
                target.confidence = "evidenced"
            if not dry_run:
                kb.write(target, force=True)
            rep["duplicate"].append(target.id)
            continue
        if p.get("origin") == "agent-finding" and target and action in ("supersedes", "conflict") and target.confidence != "assumed":
            # What an agent found out by itself is unconfirmed: it neither replaces nor disputes confirmed knowledge.
            rep["reject"].append({"statement": p.get("statement"), "reason": f"unconfirmed agent finding against {target.id} ({target.confidence}): needs the user"})
            continue
        conf = "evidenced" if p.get("origin") == "user-correction" or p.get("confidence") == "evidenced" else p.get("confidence", "assumed")
        e = Entry(id=new_id(d["statement"]), type=d["type"], statement=d["statement"][:200],
                  tags=[t for t in d["tags"] if t in kb.vocabulary][:3] or [t for t in p.get("tags", []) if t in kb.vocabulary][:3],
                  source=src, body=d.get("body", ""), valid_from=today(), confidence=conf if conf in ("verified", "evidenced", "assumed") else "assumed")
        if action == "supersedes" and target:
            e.supersedes = [target.id]
        if action == "conflict" and target:
            e.status = "disputed"
        problems = kb.problems(e)
        if problems:
            rep["invalid"].append({"statement": e.statement, "problems": problems})
            continue
        if not dry_run:
            kb.write(e)
            if action == "conflict" and target:
                target.status = "disputed"
                kb.write(target, force=True)
        rep["supersedes" if e.supersedes else "conflict" if action == "conflict" and target else "new"].append(
            {"id": e.id, "statement": e.statement, "replaces": e.supersedes, "against": target.id if target and action == "conflict" else ""})
        if p.get("_file") and not dry_run:
            try:
                os.remove(p["_file"])
            except OSError:
                pass
    return rep


def maintenance(kb: KB) -> Dict:
    """Checks that need no LLM: file sources that no longer exist, old unconfirmed assumptions."""
    rep = {"missing_files": [], "stale_assumed": []}
    cutoff = (dt.date.today() - dt.timedelta(days=kb.config.get("assumed_days", 45))).isoformat()
    roots = [Path(r).expanduser() for r in kb.config.get("file_roots", [])]
    for e in kb.current():
        for s in e.source:
            m = re.match(r"^(?:file|datei): ([^\s:@]+)", s)
            if m and roots and not any((r / m.group(1)).exists() for r in roots):
                rep["missing_files"].append({"id": e.id, "file": m.group(1)})
        if e.confidence == "assumed" and e.valid_from and e.valid_from < cutoff:
            rep["stale_assumed"].append(e.id)
    return rep


def write_report(kb: KB, rep: Dict) -> Path:
    d = kb.root / "reports"
    d.mkdir(exist_ok=True)
    lines = [f"# Curator report {today()}", ""]
    for k in ("new", "supersedes", "conflict", "duplicate", "reject", "invalid"):
        items = rep["apply"].get(k, [])
        lines.append(f"## {k} ({len(items)})")
        for it in items:
            lines.append(f"- {json.dumps(it, ensure_ascii=False) if not isinstance(it, str) else it}")
        lines.append("")
    m = rep.get("maintenance", {})
    lines += [f"## maintenance", f"- missing files: {len(m.get('missing_files', []))}", f"- stale assumptions: {len(m.get('stale_assumed', []))}"]
    path, n = d / f"{today()}.md", 1
    while path.exists():  # several runs a day: never overwrite an earlier report (it records conflict pairs)
        n += 1
        path = d / f"{today()}-{n}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def commit(kb: KB, message: str) -> None:
    if (kb.root / ".git").exists():
        subprocess.run(["git", "-C", str(kb.root), "add", "-A", "entries", "reports"], capture_output=True)
        subprocess.run(["git", "-C", str(kb.root), "-c", "user.name=agentmem curator", "-c", "user.email=curator@example.org",
                        "commit", "-qm", message], capture_output=True)


def run(kb: KB, llm: Optional[Callable] = None, dry_run: bool = False, sessions_days: int = 2,
        proposals: Optional[List[Dict]] = None) -> Dict:
    llm = llm or llm_mod.from_config(kb.config)
    state = load_state(kb)
    since = state.get("last_run", time.time() - sessions_days * 86400)
    props = proposals if proposals is not None else collect(kb, llm, since)
    decisions = compare(kb, props, llm) if props else []
    rep = {"proposals": len(props), "apply": apply(kb, decisions, dry_run), "maintenance": maintenance(kb)}
    if not dry_run:
        rep["report"] = str(write_report(kb, rep))
        if proposals is None:
            state["last_run"] = time.time()
            save_state(kb, state)
        a = rep["apply"]
        commit(kb, f"curator: {len(a['new'])} new, {len(a['supersedes'])} superseding, {len(a['conflict'])} disputed")
    return rep


def main(kb: KB, dry_run: bool = False, sessions_days: int = 2) -> int:
    rep = run(kb, dry_run=dry_run, sessions_days=sessions_days)
    a = rep["apply"]
    print(json.dumps({k: len(v) for k, v in a.items()}, ensure_ascii=False), rep.get("report", "(dry run)"))
    return 0
