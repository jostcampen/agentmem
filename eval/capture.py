"""Write-path test: feed the same user corrections to agentmem's curator and to a baseline (adapter with
`capture(src, workdir, turns, batch, llm)` and `search(workdir, text, k)`), then judge whether the needed knowledge
ends up in each knowledge base.

Both start from the frozen state (no injected cases). Corrections are fed in nightly batches.
Limitation: both receive the same pre-selected correction turns; detection of corrections in raw logs is not compared.

Usage: python3 capture.py <cases.jsonl> <sessions.jsonl> <baseline_src> <agentmem_kb> <workdir> --baseline adapter.py [--limit N]
"""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "src"))
from llm import claude_json  # noqa: E402

JUDGE = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "key": {"type": "string"}, "captured": {"type": "boolean"}, "why": {"type": "string"}},
    "required": ["key", "captured", "why"]}}}, "required": ["items"]}
JUDGE_PROMPT = """For each item: does one of the candidate knowledge-base entries state the needed knowledge (same
meaning, enough that an agent reading it would act correctly)? Partial or vaguer statements do not count.
`why` max 15 words. Items (JSON lines):
"""


def turn_for(sessions, source):
    sid, _, turn = source.partition("#")
    s = sessions.get(sid)
    if not s or not turn:
        return None
    t = next((x for x in s["turns"] if x["i"] == int(turn)), None)
    if not t:
        return None
    return {"id": source, "cwd": s.get("cwd") or "", "agent_before": (t.get("agent_before") or "")[-500:],
            "text": t["text"][:900], "ts": s.get("ts") or ""}


def run_agentmem(kb_dir: Path, turns, batch):
    from agentmem import curator
    from agentmem.sources import sessions as src
    from agentmem.store import KB
    llm = lambda p, s: claude_json(p, s)  # noqa: E731
    for i in range(0, len(turns), batch):
        kb = KB.load(kb_dir)
        props = src.proposals_from_turns(turns[i:i + batch], kb.vocabulary, kb.config.get("language", "de"), llm)
        rep = curator.run(kb, llm=llm, proposals=props)
        print("agentmem night", i // batch + 1, {k: len(v) for k, v in rep["apply"].items()}, flush=True)


def load_baseline(path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("baseline_adapter", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    ap = argparse.ArgumentParser()
    for x in ("cases", "sessions", "baseline_src", "agentmem_kb", "workdir"):
        ap.add_argument(x)
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--limit", type=int, default=0); ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--only", choices=["both", "baseline", "agentmem", "judge"], default="both")
    a = ap.parse_args()
    work = Path(a.workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    sessions = {}
    for line in open(a.sessions):
        s = json.loads(line)
        sessions[f"{s['tool']}:{s['session']}"] = s
    cases = []
    for c in map(json.loads, open(a.cases)):
        t = turn_for(sessions, c.get("source", ""))
        if t:
            cases.append((c, t))
    if a.limit:
        cases = cases[: a.limit]
    turns = [t for _, t in cases]
    print(len(cases), "cases with session turns", flush=True)
    if a.only in ("both", "agentmem"):
        am = work / "agentmem-kb"
        if am.exists():
            shutil.rmtree(am)
        shutil.copytree(a.agentmem_kb, am, ignore=shutil.ignore_patterns(".git", "inbox", "reports", ".agentmem", "migration-problems.jsonl"))
        run_agentmem(am, turns, a.batch)
    base = load_baseline(a.baseline)
    if a.only in ("both", "baseline"):
        base.capture(Path(a.baseline_src), work, turns, a.batch, claude_json)
    # judge: candidates = top 5 by text search for the need in each final KB
    from agentmem.query import search
    from agentmem.store import KB
    kb = KB.load(work / "agentmem-kb")
    items = []
    for c, _ in cases:
        am_hits = [e.statement + (" " + e.body if e.body else "") for e in search(kb, c["need"], limit=5)["entries"]]
        lg_hits = base.search(work, c["need"], 5)
        items.append({"key": f"{c['id']}|r1", "need": c["need"], "candidates": am_hits})
        items.append({"key": f"{c['id']}|r0", "need": c["need"], "candidates": lg_hits})
    import random
    random.seed(3)
    random.shuffle(items)
    out = []
    for i in range(0, len(items), 20):
        chunk = items[i:i + 20]
        anon = {f"x{n}": it["key"] for n, it in enumerate(chunk)}
        payload = "\n".join(json.dumps({"key": f"x{n}", "need": it["need"], "candidates": it["candidates"]}, ensure_ascii=False)
                            for n, it in enumerate(chunk))
        for r in claude_json(JUDGE_PROMPT + payload, JUDGE)["items"]:
            if r["key"] in anon:
                out.append(dict(r, key=anon[r["key"]]))
    with open(work / "capture-judgements.jsonl", "w") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    for v in ("r0", "r1"):
        rows = [r for r in out if r["key"].endswith(v)]
        print(v, "captured", sum(r["captured"] for r in rows), "/", len(rows))


if __name__ == "__main__":
    main()
