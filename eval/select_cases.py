"""Select and normalise test cases from labelled knowledge gaps: drop non-durable ones, merge duplicates,
assign vocabulary tags, and rebuild the situation the agent was in (first message + the instruction before the mistake).

Usage: python3 select_cases.py <gaps_unique.json> <manual_cases.jsonl> <sessions.jsonl> <agentmem.json> <out.jsonl>
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llm import claude_json  # noqa: E402

SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "keep": {"type": "boolean"}, "duplicate_of": {"type": "string"},
    "need": {"type": "string"}, "kind": {"type": "string", "enum": ["rule", "preference", "howto", "pitfall", "fact", "decision"]},
    "tags": {"type": "array", "items": {"type": "string"}}}, "required": ["id", "keep", "duplicate_of", "need", "kind", "tags"]}}},
    "required": ["items"]}

PROMPT = """You curate a test set for a team knowledge base for coding agents. Each item is a moment where the user
corrected an agent because it lacked knowledge. Keep an item only if ALL hold:
1. durable: still true and relevant in a later chat (not a one-off instruction for the current output),
2. team knowledge: a well-kept team knowledge base could reasonably have contained it before the moment,
3. checkable: from a plan of the agent one can tell whether it respected it,
4. not pure UI taste about one screen of the user's personal cockpit.
Mark duplicates (same knowledge) with duplicate_of = id of the best item of the group (keep=false for the duplicate);
prefer ids starting with T1- as representatives. For kept items write `need`: one German statement (max 180 chars),
self-contained; `kind`; `tags`: 1-3 from this vocabulary only:
{vocab}
For dropped items: need="", tags=[], kind as best guess, duplicate_of="" unless duplicate.
Items (JSON lines):
"""


def situation(sessions: dict, sid: str, turn: int, first: str) -> str:
    s = sessions.get(sid)
    if not s:
        return first
    prev = [t for t in s["turns"] if t["i"] < turn]
    if not prev:
        return first
    head = prev[0]["text"][:900]
    if len(prev) == 1:
        return head
    return head + "\n\n[… later in the same chat the user wrote:]\n" + prev[-1]["text"][:700]


def main(gaps_path, manual_path, sessions_path, cfg_path, out_path):
    vocab = json.load(open(cfg_path))["tags"]
    vocab_text = "\n".join(f"  {t}: {d}" for t, d in vocab.items())
    gaps = json.load(open(gaps_path))
    manual = [json.loads(l) for l in open(manual_path)]
    items = []
    for m in manual:
        items.append({"id": m["id"], "need": m["need"], "kind": m["kind"], "cwd": m["cwd"], "user_turn": m.get("correction", "")[:300]})
    for g in gaps:
        items.append({"id": g["id"], "need": g["need"], "kind": g["kind"], "cwd": g["cwd"], "user_turn": g["text"][:300]})
    res = []
    for i in range(0, len(items), 130):
        chunk = items[i:i + 130]
        res += claude_json(PROMPT.replace("{vocab}", vocab_text) + "\n".join(json.dumps(x, ensure_ascii=False) for x in chunk),
                           SCHEMA, model="opus")["items"]
    keep = {r["id"]: r for r in res if r["keep"] and r["need"]}
    sessions = {}
    for line in open(sessions_path):
        s = json.loads(line)
        sessions[f"{s['tool']}:{s['session']}"] = s
    out = []
    for m in manual:
        if m["id"] in keep:
            r = keep[m["id"]]
            sid, _, turn = m["source"].partition("#")
            sit = situation(sessions, sid, int(turn), m["task"]) if turn else m["task"]
            out.append({"id": m["id"], "cwd": m["cwd"], "situation": sit, "need": r["need"], "kind": r["kind"],
                        "tags": [t for t in r["tags"] if t in vocab], "source": m["source"], "user_turn": m.get("correction", "")})
    for g in gaps:
        if g["id"] in keep:
            r = keep[g["id"]]
            sid, _, turn = g["id"].partition("#")
            out.append({"id": "G-" + g["id"].split(":")[1][:8] + "-" + turn, "cwd": g["cwd"],
                        "situation": situation(sessions, sid, int(turn), g["first"]), "need": r["need"], "kind": r["kind"],
                        "tags": [t for t in r["tags"] if t in vocab], "source": g["id"], "user_turn": g["text"]})
    out = [o for o in out if o["tags"]]
    with open(out_path, "w") as f:
        for o in out:
            f.write(json.dumps(o, ensure_ascii=False) + "\n")
    print(len(items), "items ->", len(out), "cases")


if __name__ == "__main__":
    main(*sys.argv[1:6])
