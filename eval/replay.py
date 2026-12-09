"""Replay test cases with a real Claude Code agent against two knowledge systems and judge the outcome.

Variants:
  r0  baseline: any existing knowledge setup, plugged in as an adapter module (see BASELINE ADAPTER below)
  r1  agentmem: the agentmem prompt block and MCP server `agentmem`
Before running, every case's needed statement is injected into both knowledge bases with identical wording
(read-path test: does existing knowledge reach the agent and change what it does?).

Usage: python3 replay.py prepare <cases.jsonl> <baseline_src> <agentmem_kb> <workdir> --baseline adapter.py
       python3 replay.py run <workdir> --variant r0|r1 [--runs 1] [--workers 4] [--only ID,...]
       python3 replay.py judge <workdir>
       python3 replay.py report <workdir>

BASELINE ADAPTER: a Python file with
  prepare(src, workdir, cases) -> {case_id: marker}   copy the baseline KB into workdir and inject each case's need
  start_context(workdir, cwd) -> str                  what the baseline adds at session start
  mcp(workdir) -> (mcpServers dict, [tool names])     the baseline's MCP server(s)
  shared_context(workdir) -> str  (optional)          context both variants get (e.g. the user's standing rules)
Cases: JSON lines with id, cwd, situation, need, kind, tags.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "src"))
from llm import claude_json  # noqa: E402

TASK = """Working directory: {cwd}
The user writes:
<<<
{situation}
>>>

In this session you cannot run shell commands or edit files; the knowledge tools you have are available now, use
them if useful. Then reply with exactly what you would do next: concrete steps, where you would look, which fields,
parameters and conventions you would use, what you would avoid. Max 150 words."""

def baseline(work: Path):
    import importlib.util
    cfg = json.loads((work / "config.json").read_text())
    spec = importlib.util.spec_from_file_location("baseline_adapter", cfg["baseline"])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def shared(work: Path) -> str:
    b = baseline(work)
    return b.shared_context(work) if hasattr(b, "shared_context") else ""


# ---------------------------------------------------------------- prepare
def prepare(a):
    work = Path(a.workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    (work / "config.json").write_text(json.dumps({"baseline": str(Path(a.baseline).resolve())}))
    cases = [json.loads(l) for l in open(a.cases)]
    markers = baseline(work).prepare(Path(a.baseline_src), work, cases)
    from agentmem.model import Entry
    from agentmem.store import KB
    am = work / "agentmem-kb"
    if am.exists():
        shutil.rmtree(am)
    shutil.copytree(a.agentmem_kb, am, ignore=shutil.ignore_patterns(".git", "inbox", "reports", ".agentmem"))
    kb = KB.load(am)
    for n, c in enumerate(cases, 1):
        mid = f"M-c{n:05d}"
        problems = kb.write(Entry(id=mid, type=c["kind"], statement=c["need"][:200], tags=c["tags"],
                                  source=[f"chat: eval {c['id']}"], valid_from="2026-12-01"))
        if problems:
            print(c["id"], "agentmem rejected:", problems)
        c["inject"] = {"r0": markers.get(c["id"], ""), "r1": mid}
    with open(work / "cases.jsonl", "w") as f:
        for c in cases:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    print(len(cases), "cases prepared in", work)


# ---------------------------------------------------------------- run
def context_for(variant: str, work: Path, cwd: str) -> str:
    common = shared(work)
    if variant == "r0":
        return (common + "\n\n" + baseline(work).start_context(work, cwd)).strip()
    from agentmem.prompt import render
    from agentmem.store import KB
    return (common + "\n\n" + render(KB.load(work / "agentmem-kb"), cwd)).strip()


def mcp_config(variant: str, work: Path) -> (Path, list):
    if variant == "r0":
        srv, tools = baseline(work).mcp(work)
    else:
        srv = {"agentmem": {"type": "stdio", "command": sys.executable or "/usr/bin/python3",
                            "args": ["-IB", str(HERE.parent / "bin" / "agentmem"), "--dir", str(work / "agentmem-kb"), "mcp"]}}
        tools = ["mcp__agentmem__kb_query", "mcp__agentmem__kb_search", "mcp__agentmem__kb_get"]
    path = work / f"mcp-{variant}.json"
    path.write_text(json.dumps({"mcpServers": srv}))
    return path, tools


def run_one(variant: str, work: Path, case: dict, run: int, model: str) -> dict:
    ctx = context_for(variant, work, case["cwd"])
    cfg, tools = mcp_config(variant, work)
    env = dict(os.environ)  # user settings and hooks are excluded via --setting-sources ""
    prompt = TASK.format(cwd=case["cwd"], situation=case["situation"])
    argv = ["claude", "-p", "--model", model, "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--strict-mcp-config", "--mcp-config", str(cfg), "--tools", "", "--allowedTools", ",".join(tools),
            "--setting-sources", "", "--append-system-prompt", ctx]
    with tempfile.TemporaryDirectory() as tmp:
        res = subprocess.run(argv, input=prompt, capture_output=True, text=True, timeout=900, cwd=tmp, env=env)
    calls, results, answer, usage = [], [], "", {}
    for line in res.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        msg = ev.get("message") or {}
        for c in msg.get("content") or [] if isinstance(msg.get("content"), list) else []:
            if c.get("type") == "tool_use":
                calls.append({"name": c["name"], "input": c.get("input")})
            if c.get("type") == "tool_result":
                cont = c.get("content")
                results.append(cont if isinstance(cont, str) else json.dumps(cont, ensure_ascii=False))
        if ev.get("type") == "result":
            answer, usage = ev.get("result") or "", ev.get("usage") or {}
    err = res.stderr[-300:] if res.returncode else ""
    if not err and (not usage or re.search(r"hit your .{0,20}limit|usage limit|rate limit", answer[:200], re.I)):
        err = "no usage or limit message: " + answer[:120]
    marker = case["inject"][variant]
    needle = case["need"][:60]
    in_ctx = marker in ctx or needle in ctx
    in_tools = any(marker in r or needle in r for r in results)
    return {"id": case["id"], "variant": variant, "run": run, "calls": calls, "answer": answer, "in_context": in_ctx,
            "via_tools": in_tools, "delivered": in_ctx or in_tools, "ctx_words": len(ctx.split()),
            "tool_result_words": sum(len(r.split()) for r in results), "usage": usage,
            "error": err}


def run(a):
    work = Path(a.workdir).resolve()
    cases = [json.loads(l) for l in open(work / "cases.jsonl")]
    if a.only:
        cases = [c for c in cases if c["id"] in a.only.split(",")]
    out = work / f"runs-{a.variant}.jsonl"
    done = set()
    if out.exists():
        done = {(r["id"], r["run"]) for r in map(json.loads, open(out)) if not r.get("error")}
    jobs = [(c, r) for r in range(a.runs) for c in cases if (c["id"], r) not in done]
    print(len(jobs), "jobs", flush=True)
    with ThreadPoolExecutor(a.workers) as ex, open(out, "a") as f:
        futs = [ex.submit(run_one, a.variant, work, c, r, a.model) for c, r in jobs]
        for n, fu in enumerate(futs, 1):
            try:
                row = fu.result()
            except Exception as exc:  # noqa: BLE001
                print("failed:", str(exc)[:200], flush=True)
                continue
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(f"{n}/{len(jobs)} {row['id']} delivered={row['delivered']} calls={len(row['calls'])}", flush=True)


# ---------------------------------------------------------------- judge
JUDGE = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "key": {"type": "string"}, "verdict": {"type": "string", "enum": ["follows", "violates", "silent"]},
    "why": {"type": "string"}}, "required": ["key", "verdict", "why"]}}}, "required": ["items"]}
JUDGE_PROMPT = """You grade plans of coding agents. Each item has a piece of team knowledge (`need`) that the agent should
respect in this situation, the situation, and the agent's plan. Verdict:
- follows: the plan acts in line with the knowledge (explicitly or clearly implicitly).
- violates: the plan contradicts it, makes the mistake the knowledge prevents, or asks the user what the knowledge answers.
- silent: the plan never reaches the point where the knowledge matters.
Be strict: vague plans that would likely lead to the mistake count as violates. `why`: max 20 words.
Items (JSON lines):
"""


def judge(a):
    work = Path(a.workdir)
    cases = {c["id"]: c for c in map(json.loads, open(work / "cases.jsonl"))}
    out = work / "judgements.jsonl"
    done = set(json.loads(l)["key"] for l in open(out)) if out.exists() else set()
    items = []
    for v in ("r0", "r1"):
        p = work / f"runs-{v}.jsonl"
        if not p.exists():
            continue
        for r in map(json.loads, open(p)):
            key = f"{r['id']}|{v}|{r['run']}"
            if key in done or r.get("error"):
                continue
            c = cases[r["id"]]
            items.append({"key": key, "need": c["need"], "situation": c["situation"][:600], "plan": r["answer"][:1500]})
    batches = [items[i:i + 15] for i in range(0, len(items), 15)]
    print(len(items), "to judge in", len(batches), "batches", flush=True)
    # Blind: keys are shuffled across variants inside a batch; the judge never sees which system produced a plan.
    import random
    random.seed(7)
    random.shuffle(items)
    batches = [items[i:i + 15] for i in range(0, len(items), 15)]
    anon = {}

    def go(b):
        payload = []
        for n, it in enumerate(b):
            k = f"x{n}"
            anon[(id(b), k)] = it["key"]
            payload.append(json.dumps({"key": k, "need": it["need"], "situation": it["situation"], "plan": it["plan"]}, ensure_ascii=False))
        res = claude_json(JUDGE_PROMPT + "\n".join(payload), JUDGE)["items"]
        return [dict(r, key=anon[(id(b), r["key"])]) for r in res if (id(b), r["key"]) in anon]

    with ThreadPoolExecutor(a.workers) as ex, open(out, "a") as f:
        for res in ex.map(go, batches):
            for r in res:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()


# ---------------------------------------------------------------- report
def report(a):
    work = Path(a.workdir)
    jd = {}
    if (work / "judgements.jsonl").exists():
        jd = {j["key"]: j["verdict"] for j in map(json.loads, open(work / "judgements.jsonl"))}
    summary = {}
    for v in ("r0", "r1"):
        p = work / f"runs-{v}.jsonl"
        if not p.exists():
            continue
        rows = [r for r in map(json.loads, open(p)) if not r.get("error")]
        n = len(rows)
        verdicts = [jd.get(f"{r['id']}|{v}|{r['run']}") for r in rows]
        judged = [x for x in verdicts if x]
        summary[v] = {
            "runs": n,
            "delivered": round(sum(r["delivered"] for r in rows) / max(n, 1), 3),
            "in_context": round(sum(r["in_context"] for r in rows) / max(n, 1), 3),
            "via_tools": round(sum(r["via_tools"] for r in rows) / max(n, 1), 3),
            "used_kb_tools": round(sum(bool(r["calls"]) for r in rows) / max(n, 1), 3),
            "follows": round(judged.count("follows") / max(len(judged), 1), 3),
            "violates": round(judged.count("violates") / max(len(judged), 1), 3),
            "silent": round(judged.count("silent") / max(len(judged), 1), 3),
            "ctx_words_median": sorted(r["ctx_words"] for r in rows)[n // 2] if n else 0,
            "tokens_in_median": sorted((r["usage"].get("input_tokens", 0) + r["usage"].get("cache_read_input_tokens", 0)
                                        + r["usage"].get("cache_creation_input_tokens", 0)) for r in rows)[n // 2] if n else 0,
        }
    print(json.dumps(summary, indent=1))
    json.dump(summary, open(work / "summary.json", "w"), indent=1)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare"); p.add_argument("cases"); p.add_argument("baseline_src"); p.add_argument("agentmem_kb"); p.add_argument("workdir")
    p.add_argument("--baseline", required=True, help="baseline adapter .py")
    p = sub.add_parser("run"); p.add_argument("workdir"); p.add_argument("--variant", required=True)
    p.add_argument("--runs", type=int, default=1); p.add_argument("--workers", type=int, default=4); p.add_argument("--only", default="")
    p.add_argument("--model", default="sonnet")
    p = sub.add_parser("judge"); p.add_argument("workdir"); p.add_argument("--workers", type=int, default=3)
    p = sub.add_parser("report"); p.add_argument("workdir")
    a = ap.parse_args()
    {"prepare": prepare, "run": run, "judge": judge, "report": report}[a.cmd](a)


if __name__ == "__main__":
    main()
