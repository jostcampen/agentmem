"""Command line: agentmem <command> [...]. Read commands never modify the knowledge base."""
import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .model import Entry, new_id, today
from .prompt import render
from .query import fmt, query, search
from .store import KB


def _kb(a) -> KB:
    return KB.load(Path(a.dir).expanduser() if a.dir else None)


def cmd_validate(a) -> int:
    kb = _kb(a)
    bad = dict(kb.errors)
    for e in kb.entries.values():
        p = kb.problems(e)
        if p:
            bad[e.id] = "; ".join(p)
    for k, v in sorted(bad.items()):
        print(f"{k}: {v}")
    cur = kb.current()
    print(f"{len(kb.entries)} entries, {len(cur)} current, {len(bad)} with problems")
    return 1 if bad else 0


def cmd_prompt(a) -> int:
    print(render(_kb(a), a.cwd or "", a.budget))
    return 0


def cmd_query(a) -> int:
    kb = _kb(a)
    res = query(kb, a.tag, a.type, history=a.history, limit=a.limit, text=a.text or "", related=5 if a.text else 0)
    if a.json:
        print(json.dumps({"count": res["count"], "entries": [e.__dict__ for e in res["entries"]],
                          **{k: v for k, v in res.items() if k not in ("count", "entries")}}, ensure_ascii=False))
        return 0
    for e in res["entries"]:
        print(fmt(e, detail=True))
    if res["count"] > len(res["entries"]):
        print(f"… {res['count'] - len(res['entries'])} more (raise --limit)")
    if res.get("related"):
        print("related (other tags):")
        for e in res["related"]:
            print(fmt(e, detail=True))
    if res.get("unknown_tags"):
        print(f"unknown tags {res['unknown_tags']}; did you mean {res['did_you_mean']}?")
    if not res["count"]:
        print("no current entries")
    return 0


def cmd_search(a) -> int:
    kb = _kb(a)
    res = search(kb, " ".join(a.words), a.type, a.limit)
    for e in res["entries"]:
        print(fmt(e, detail=True))
    if res.get("suggested_tags"):
        print("tags to query:", " ".join(res["suggested_tags"]))
    return 0


def cmd_get(a) -> int:
    kb = _kb(a)
    for i in a.ids:
        e = kb.entries.get(i)
        if not e:
            print(f"{i}: not found")
            continue
        print(json.dumps(e.__dict__, ensure_ascii=False, indent=1))
    return 0


def cmd_propose(a) -> int:
    kb = _kb(a)
    prop = json.loads(sys.stdin.read()) if a.statement == "-" else {
        "statement": a.statement, "type": a.type, "tags": a.tag or [], "source": a.source or [], "body": a.body or ""}
    prop.setdefault("proposed", today())
    path = kb.propose(prop)
    print(f"proposed: {path.name} (the curator merges it)")
    return 0


def cmd_add(a) -> int:
    """Direct write with validation (for the curator, migrations and tests; agents use propose)."""
    kb = _kb(a)
    e = Entry(id=new_id(a.statement), type=a.type, statement=a.statement, tags=a.tag or [], source=a.source or [],
              body=a.body or "", valid_from=today(), confidence=a.confidence, core=a.core)
    problems = kb.write(e)
    if problems:
        print("rejected: " + "; ".join(problems))
        return 1
    print(e.id)
    return 0


def cmd_hook(a) -> int:
    from . import hooks
    return hooks.main(a.event, _kb(a))


def cmd_mcp(a) -> int:
    from . import mcp_server
    return mcp_server.serve(_kb(a).root)


def cmd_curate(a) -> int:
    from . import curator
    return curator.main(_kb(a), dry_run=a.dry_run, sessions_days=a.days)


def cmd_install(a) -> int:
    from . import install
    kb = _kb(a)
    if a.remove:
        lines = install.uninstall(claude=not a.codex_only, codex=not a.claude_only)
    else:
        lines = install.install(kb.root, claude=not a.codex_only, codex=not a.claude_only, hooks_only=a.hooks_only)
    print("\n".join(lines))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agentmem", description="Typed, tagged team knowledge for coding agents.")
    ap.add_argument("--dir", help="knowledge base directory (default: $AGENTMEM_DIR or nearest agentmem.json)")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate").set_defaults(f=cmd_validate)
    p = sub.add_parser("prompt"); p.add_argument("--cwd"); p.add_argument("--budget", type=int, default=0); p.set_defaults(f=cmd_prompt)
    p = sub.add_parser("query"); p.add_argument("--tag", action="append"); p.add_argument("--type", action="append")
    p.add_argument("--history", action="store_true"); p.add_argument("--limit", type=int, default=50); p.add_argument("--json", action="store_true")
    p.add_argument("--text", help="rank by relevance to this text")
    p.set_defaults(f=cmd_query)
    p = sub.add_parser("search"); p.add_argument("words", nargs="+"); p.add_argument("--type", action="append")
    p.add_argument("--limit", type=int, default=10); p.set_defaults(f=cmd_search)
    p = sub.add_parser("get"); p.add_argument("ids", nargs="+"); p.set_defaults(f=cmd_get)
    for name, fn in (("propose", cmd_propose), ("add", cmd_add)):
        p = sub.add_parser(name); p.add_argument("statement", help="the statement, or - to read a JSON proposal from stdin")
        p.add_argument("--type", default="fact"); p.add_argument("--tag", action="append"); p.add_argument("--source", action="append")
        p.add_argument("--body"); p.add_argument("--confidence", default="evidenced"); p.add_argument("--core", action="store_true")
        p.set_defaults(f=fn)
    p = sub.add_parser("hook"); p.add_argument("event", choices=["session-start", "pre-tool"]); p.set_defaults(f=cmd_hook)
    sub.add_parser("mcp").set_defaults(f=cmd_mcp)
    p = sub.add_parser("curate"); p.add_argument("--dry-run", action="store_true"); p.add_argument("--days", type=int, default=2)
    p.set_defaults(f=cmd_curate)
    p = sub.add_parser("install", help="register hooks and MCP server in Claude Code and Codex")
    p.add_argument("--remove", action="store_true"); p.add_argument("--claude-only", action="store_true")
    p.add_argument("--codex-only", action="store_true"); p.add_argument("--hooks-only", action="store_true")
    p.set_defaults(f=cmd_install)
    a = ap.parse_args(argv)
    return a.f(a)


if __name__ == "__main__":
    sys.exit(main())
